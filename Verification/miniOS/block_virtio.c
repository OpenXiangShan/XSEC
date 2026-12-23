#include "inc/buf.h"
#include "inc/fs.h"
#include "inc/riscv.h"
#include "inc/spinlock.h"
#include "inc/type.h"
#include "inc/vm.h"

#define VIRTIO0 0x10001000UL
#define VIRTIO_STRIDE 0x1000UL
#define VIRTIO_NSLOTS 8

#define VIRTIO_MMIO_MAGIC_VALUE     0x000
#define VIRTIO_MMIO_VERSION         0x004
#define VIRTIO_MMIO_DEVICE_ID       0x008
#define VIRTIO_MMIO_STATUS          0x070
#define VIRTIO_MMIO_QUEUE_SEL       0x030
#define VIRTIO_MMIO_QUEUE_NUM_MAX   0x034
#define VIRTIO_MMIO_QUEUE_NUM       0x038
#define VIRTIO_MMIO_QUEUE_READY     0x044
#define VIRTIO_MMIO_QUEUE_NOTIFY    0x050
#define VIRTIO_MMIO_INTERRUPT_STATUS 0x060
#define VIRTIO_MMIO_INTERRUPT_ACK   0x064
#define VIRTIO_MMIO_DRIVER_FEATURES_SEL 0x024
#define VIRTIO_MMIO_DRIVER_FEATURES 0x020
#define VIRTIO_MMIO_GUEST_PAGE_SIZE 0x028
#define VIRTIO_MMIO_QUEUE_PFN       0x040
#define VIRTIO_MMIO_QUEUE_DESC_LOW  0x080
#define VIRTIO_MMIO_QUEUE_DESC_HIGH 0x084
#define VIRTIO_MMIO_QUEUE_AVAIL_LOW 0x090
#define VIRTIO_MMIO_QUEUE_AVAIL_HIGH 0x094
#define VIRTIO_MMIO_QUEUE_USED_LOW  0x0a0
#define VIRTIO_MMIO_QUEUE_USED_HIGH 0x0a4

#define VIRTIO_STATUS_ACKNOWLEDGE 1
#define VIRTIO_STATUS_DRIVER      2
#define VIRTIO_STATUS_DRIVER_OK   4
#define VIRTIO_STATUS_FEATURES_OK 8

#define VIRTIO_F_VERSION_1 32

#define VIRTIO_BLK_T_IN 0
#define VIRTIO_BLK_T_OUT 1
#define VIRTQ_DESC_F_NEXT  1
#define VIRTQ_DESC_F_WRITE 2

#define NUM 8

struct virtq_desc {
    uint64 addr;
    uint32 len;
    uint16 flags;
    uint16 next;
};

struct virtq_avail {
    uint16 flags;
    uint16 idx;
    uint16 ring[NUM];
};

struct virtq_used_elem {
    uint32 id;
    uint32 len;
};

struct virtq_used {
    uint16 flags;
    uint16 idx;
    struct virtq_used_elem ring[NUM];
};

struct virtio_blk_req {
    uint32 type;
    uint32 reserved;
    uint64 sector;
};

static uchar queue[2 * PGSIZE] __attribute__((aligned(PGSIZE)));
static struct virtio_blk_req req __attribute__((aligned(16)));
static volatile uchar status;
static volatile int disk_ready;
static uint16 used_idx;
static uint64 virtio_base = VIRTIO0;
static struct spinlock virtio_lock;

#define DESC ((struct virtq_desc*)queue)
#define AVAIL ((struct virtq_avail*)(queue + NUM * sizeof(struct virtq_desc)))
#define USED ((volatile struct virtq_used*)(queue + PGSIZE))

static uint32 virtio_read(uint64 off) {
    return *(volatile uint32*)(virtio_base + off);
}

static void virtio_write(uint64 off, uint32 val) {
    *(volatile uint32*)(virtio_base + off) = val;
}

static void set64(uint64 lowoff, uint64 val) {
    virtio_write(lowoff, (uint32)val);
    virtio_write(lowoff + 4, (uint32)(val >> 32));
}

static uint64 kva2pa(void* va) {
    uint64 addr = (uint64)va;
    pagetable_t pagetable = (pagetable_t)((r_satp() & ((1UL << 44) - 1)) << PGSHIFT);
    pte_t* pte;

    if (addr < KERNBASE) {
        return addr;
    }
    pte = walk(pagetable, addr, 0);
    if (pte == NULL || (*pte & RISCV_PTE_V) == 0) {
        panic("[virtio] unmapped dma address");
    }
    return PTE2PA(*pte) + (addr & (PGSIZE - 1));
}

static void virtio_init(void) {
    uint32 status_bits;

    if (disk_ready) {
        return;
    }

    spinlock_init(&virtio_lock, "virtio disk");

    for (int i = 0; i < VIRTIO_NSLOTS; i++) {
        virtio_base = VIRTIO0 + i * VIRTIO_STRIDE;
        if (virtio_read(VIRTIO_MMIO_MAGIC_VALUE) == 0x74726976 &&
            virtio_read(VIRTIO_MMIO_VERSION) >= 1 &&
            virtio_read(VIRTIO_MMIO_DEVICE_ID) == 2) {
            break;
        }
    }
    if (virtio_read(VIRTIO_MMIO_MAGIC_VALUE) != 0x74726976 ||
        virtio_read(VIRTIO_MMIO_VERSION) < 1 ||
        virtio_read(VIRTIO_MMIO_DEVICE_ID) != 2) {
        panic("[virtio] missing block device");
    }

    virtio_write(VIRTIO_MMIO_STATUS, 0);
    status_bits = VIRTIO_STATUS_ACKNOWLEDGE;
    virtio_write(VIRTIO_MMIO_STATUS, status_bits);
    status_bits |= VIRTIO_STATUS_DRIVER;
    virtio_write(VIRTIO_MMIO_STATUS, status_bits);

    virtio_write(VIRTIO_MMIO_DRIVER_FEATURES_SEL, 0);
    virtio_write(VIRTIO_MMIO_DRIVER_FEATURES, 0);
    if (virtio_read(VIRTIO_MMIO_VERSION) == 2) {
        virtio_write(VIRTIO_MMIO_DRIVER_FEATURES_SEL, 1);
        virtio_write(VIRTIO_MMIO_DRIVER_FEATURES, 1U << (VIRTIO_F_VERSION_1 - 32));
    }
    status_bits |= VIRTIO_STATUS_FEATURES_OK;
    virtio_write(VIRTIO_MMIO_STATUS, status_bits);
    if ((virtio_read(VIRTIO_MMIO_STATUS) & VIRTIO_STATUS_FEATURES_OK) == 0) {
        panic("[virtio] features not accepted");
    }

    virtio_write(VIRTIO_MMIO_QUEUE_SEL, 0);
    if (virtio_read(VIRTIO_MMIO_QUEUE_NUM_MAX) < NUM) {
        panic("[virtio] queue too small");
    }
    virtio_write(VIRTIO_MMIO_QUEUE_NUM, NUM);

    if (virtio_read(VIRTIO_MMIO_VERSION) == 1) {
        virtio_write(VIRTIO_MMIO_GUEST_PAGE_SIZE, PGSIZE);
        virtio_write(VIRTIO_MMIO_QUEUE_PFN, kva2pa(queue) >> PGSHIFT);
    } else {
        set64(VIRTIO_MMIO_QUEUE_DESC_LOW, kva2pa(DESC));
        set64(VIRTIO_MMIO_QUEUE_AVAIL_LOW, kva2pa(AVAIL));
        set64(VIRTIO_MMIO_QUEUE_USED_LOW, kva2pa((void*)USED));
    }

    virtio_write(VIRTIO_MMIO_QUEUE_READY, 1);
    status_bits |= VIRTIO_STATUS_DRIVER_OK;
    virtio_write(VIRTIO_MMIO_STATUS, status_bits);
    disk_ready = 1;
}

static void virtio_rw(uint dev, uint blockno, struct buf* b, int write) {
    (void)dev;
    virtio_init();
    spinlock_acquire(&virtio_lock);

    req.type = write ? VIRTIO_BLK_T_OUT : VIRTIO_BLK_T_IN;
    req.reserved = 0;
    req.sector = blockno;
    status = 0xff;

    DESC[0].addr = kva2pa(&req);
    DESC[0].len = sizeof(req);
    DESC[0].flags = VIRTQ_DESC_F_NEXT;
    DESC[0].next = 1;

    DESC[1].addr = kva2pa(b->data);
    DESC[1].len = MINIOS_BSIZE;
    DESC[1].flags = VIRTQ_DESC_F_NEXT | (write ? 0 : VIRTQ_DESC_F_WRITE);
    DESC[1].next = 2;

    DESC[2].addr = kva2pa((void*)&status);
    DESC[2].len = 1;
    DESC[2].flags = VIRTQ_DESC_F_WRITE;
    DESC[2].next = 0;

    AVAIL->ring[AVAIL->idx % NUM] = 0;
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    AVAIL->idx++;
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    virtio_write(VIRTIO_MMIO_QUEUE_NOTIFY, 0);

    uint64 spins = 0;
    while (__atomic_load_n(&USED->idx, __ATOMIC_ACQUIRE) == used_idx) {
        if (++spins == 100000000UL) {
            panic("[virtio] disk read timeout");
        }
    }
    used_idx++;
    virtio_write(VIRTIO_MMIO_INTERRUPT_ACK, virtio_read(VIRTIO_MMIO_INTERRUPT_STATUS));
    if (status != 0) {
        spinlock_release(&virtio_lock);
        panic("[virtio] disk io failed");
    }
    spinlock_release(&virtio_lock);
}

void bread(uint dev, uint blockno, struct buf* b) {
    virtio_rw(dev, blockno, b, 0);
}

void bwrite(uint dev, uint blockno, struct buf* b) {
    virtio_rw(dev, blockno, b, 1);
}
