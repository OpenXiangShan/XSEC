#include "inc/buf.h"
#include "inc/fs.h"
#include "inc/platform.h"
#include "inc/riscv.h"
#include "inc/type.h"
#include "inc/vm.h"

#define RISCV_AT_FDCWD ((uint64)-100)
#define RISCV_O_RDWR 2
#define SYS_OPENAT 56
#define SYS_CLOSE 57
#define SYS_PREAD 67
#define SYS_PWRITE 68

extern volatile uint64 tohost;
extern volatile uint64 fromhost;

static volatile uint64 syscall_args[8] __attribute__((aligned(64)));
static int fs_fd = -1;
#ifndef MINIOS_SPIKE_FS_IMAGE_PATH
#define MINIOS_SPIKE_FS_IMAGE_PATH "build/fs.spike.img"
#endif

static char fs_image_path[] = MINIOS_SPIKE_FS_IMAGE_PATH;

static uint64 kva2pa(void* va) {
    uint64 addr = (uint64)va;
    pagetable_t pagetable = (pagetable_t)((r_satp() & ((1UL << 44) - 1)) << PGSHIFT);
    pte_t* pte;

    if (addr < KERNBASE) {
        return addr;
    }
    pte = walk(pagetable, addr, 0);
    if (pte == NULL || (*pte & RISCV_PTE_V) == 0) {
        panic("[block] unmapped host io address");
    }
    return PTE2PA(*pte) + (addr & (PGSIZE - 1));
}

static uint64 htif_syscall(uint64 n, uint64 a0, uint64 a1, uint64 a2,
                           uint64 a3, uint64 a4, uint64 a5) {
    uint64 ret;

    platform_htif_acquire();
    syscall_args[0] = n;
    syscall_args[1] = a0;
    syscall_args[2] = a1;
    syscall_args[3] = a2;
    syscall_args[4] = a3;
    syscall_args[5] = a4;
    syscall_args[6] = a5;
    syscall_args[7] = 0;

    asm volatile("fence rw, rw" ::: "memory");
    platform_htif_send_locked(0, 0, kva2pa((void*)&syscall_args[0]));
    (void)platform_htif_wait_response_locked(0, 0);

    ret = syscall_args[0];
    platform_htif_release();
    return ret;
}

static void block_open(void) {
    uint64 ret;

    if (fs_fd >= 0) {
        return;
    }

    ret = htif_syscall(SYS_OPENAT, RISCV_AT_FDCWD, (uint64)fs_image_path,
                       sizeof(fs_image_path), RISCV_O_RDWR, 0, 0);
    if ((sint64)ret < 0) {
        panic("[block] open build/fs.spike.img failed");
    }
    fs_fd = (int)ret;
}

void bread(uint dev, uint blockno, struct buf* b) {
    uint64 off;
    uint64 ret;

    (void)dev;
    block_open();

    off = (uint64)blockno * MINIOS_BSIZE;
    ret = htif_syscall(SYS_PREAD, (uint64)fs_fd, kva2pa(b->data),
                       MINIOS_BSIZE, off, 0, 0);
    if (ret != MINIOS_BSIZE) {
        panic("[block] host fs image read failed");
    }
}

void bwrite(uint dev, uint blockno, struct buf* b) {
    uint64 off;
    uint64 ret;

    (void)dev;
    block_open();

    off = (uint64)blockno * MINIOS_BSIZE;
    ret = htif_syscall(SYS_PWRITE, (uint64)fs_fd, kva2pa(b->data),
                       MINIOS_BSIZE, off, 0, 0);
    if (ret != MINIOS_BSIZE) {
        panic("[block] host fs image write failed");
    }
}

void block_close(void) {
    if (fs_fd >= 0) {
        (void)htif_syscall(SYS_CLOSE, (uint64)fs_fd, 0, 0, 0, 0, 0);
        fs_fd = -1;
    }
}
