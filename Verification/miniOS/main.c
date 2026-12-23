#include "inc/type.h"
#include "inc/riscv.h"
#include "inc/kalloc.h"
#include "inc/kprintf.h"
#include "inc/vm.h"
#include "inc/proc.h"
#include "inc/platform.h"
#include "inc/fs.h"
#include "inc/trap.h"

static volatile uint platform_ready;
static volatile uint boot_allocator_ready;
static volatile uint boot_page_table_ready;
static volatile uint boot_kpt_ready_count;
static pagetable_t hart_kpt[NCPU];

#ifdef CONFIG_USE_SV39
#define MINIOS_VM_MODE "sv39"
#elif defined(CONFIG_USE_SV48)
#define MINIOS_VM_MODE "sv48"
#elif defined(CONFIG_USE_SV57)
#define MINIOS_VM_MODE "sv57"
#else
#define MINIOS_VM_MODE "unknown"
#endif

static void halt(int code) {
    if (code == 0) {
        kprintf("minios tests passed\n");
    } else {
        kprintf("minios tests failed\n");
    }
    platform_halt(code);
}

static void expect(int cond) {
    if (!cond) {
        halt(1);
    }
}

static int bytes_equal(const char* a, const char* b, uint64 n) {
    for (uint64 i = 0; i < n; i = i + 1) {
        if (a[i] != b[i]) {
            return 0;
        }
    }
    return 1;
}

static void test_kalloc(void) {
    void* a = kalloc();
    void* b = kalloc();

    expect(a != NULL);
    expect(b != NULL);
    expect(a != b);
    expect(((uint64)a % PGSIZE) == 0);
    expect(((uint64)b % PGSIZE) == 0);

    kfree(a);
    void* c = kalloc();
    expect(c == a);

    kfree(b);
    kfree(c);
}

static void test_uvm(void) {
    char src[] = "minios-vm";
    char dst[sizeof(src)];
    pagetable_t pt = uvmcreate();
    expect(pt != NULL);

    uint64 sz = uvmalloc(pt, 0, 2 * PGSIZE, RISCV_PTE_W);
    expect(sz == 2 * PGSIZE);
    expect(walkaddr(pt, 0) != 0);
    expect(walkaddr(pt, PGSIZE) != 0);

    expect(copyout(pt, 32, src, sizeof(src)) == 0);
    expect(copyin(pt, dst, 32, sizeof(dst)) == 0);
    expect(bytes_equal(src, dst, sizeof(src)));

    pagetable_t child = uvmcreate();
    expect(child != NULL);
    expect(uvmcopy(pt, child, sz) == 0);
    memset(dst, 0, sizeof(dst));
    expect(copyin(child, dst, 32, sizeof(dst)) == 0);
    expect(bytes_equal(src, dst, sizeof(src)));

    uvmfree(child, sz);
    uvmfree(pt, sz);
}

void main(void) {
    uint64 hartid = r_tp();

    if (hartid == 0) {
        platform_init();
        kprintf_init();
        __atomic_store_n(&platform_ready, 1, __ATOMIC_RELEASE);
    } else {
        while (__atomic_load_n(&platform_ready, __ATOMIC_ACQUIRE) == 0) {
            ;
        }
    }

    kprintf("minios booting on core %lu\n", hartid);

    intr_off();

    if (hartid == 0) {
        kinit();
        proc_init();
        __atomic_store_n(&boot_allocator_ready, 1, __ATOMIC_RELEASE);
    } else {
        while (__atomic_load_n(&boot_allocator_ready, __ATOMIC_ACQUIRE) == 0) {
            ;
        }
    }

    expect(hartid < NCPU);
    hart_kpt[hartid] = kvmmake();
    expect(hart_kpt[hartid] != NULL);
    kvminithart_pagetable(hart_kpt[hartid]);
    trapinithart();
    kprintf("minios core %lu installed %s kpt %p satp 0x%lx\n",
            hartid, MINIOS_VM_MODE, (uint64)hart_kpt[hartid], r_satp());
    __atomic_add_fetch(&boot_kpt_ready_count, 1, __ATOMIC_ACQ_REL);

    if (hartid == 0) {
        while (__atomic_load_n(&boot_kpt_ready_count, __ATOMIC_ACQUIRE) < NCPU) {
            ;
        }
        kernel_pt = hart_kpt[0];
        test_kalloc();
        test_uvm();
        fsinit(1);
        userinit();
        __atomic_store_n(&boot_page_table_ready, 1, __ATOMIC_RELEASE);
        scheduler();
    }

    while (__atomic_load_n(&boot_page_table_ready, __ATOMIC_ACQUIRE) == 0) {
        ;
    }

    scheduler();

    for (;;) {
        asm volatile("wfi");
    }
}
