// minios (virtual) memory management

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/vm.c

#include "inc/riscv.h"
#include "inc/type.h"
#include "inc/vm.h"
#include "inc/kalloc.h"
#include "inc/proc.h"

#ifdef PLATFORM_QEMU
#define QEMU_VIRT_TEST  0x100000UL
#define QEMU_VIRT_VIRTIO0 0x10001000UL
#define QEMU_VIRT_UART0 0x10000000UL
#endif

#ifdef PLATFORM_XIANGSHAN
#define XIANGSHAN_CLINT 0x38000000UL
#define XIANGSHAN_UARTLITE 0x40600000UL
#endif

#ifdef PLATFORM_NEMU
#define NEMU_CLINT 0x38000000UL
#define NEMU_UART16550 0x310b0000UL
#endif

// kernel page table, shared among all cpus
pagetable_t kernel_pt;

extern char etext[];  // end of kernel code, set by the linker
extern char trampoline[];  // points to the address of function in trampoline.S

#ifdef CONFIG_USE_SV39
pte_t* walk(pagetable_t pagetable, uint64 va, int alloc) {
    return (pte_t*) sv39_walk(pagetable, va, alloc);
}
#endif

#ifdef CONFIG_USE_SV48
pte_t* walk(pagetable_t pagetable, uint64 va, int alloc) {
    return (pte_t*) sv48_walk(pagetable, va, alloc);
}
#endif

#ifdef CONFIG_USE_SV57
pte_t* walk(pagetable_t pagetable, uint64 va, int alloc) {
    return (pte_t*) sv57_walk(pagetable, va, alloc);
}
#endif

// build the page table for kernel, will map devices here
pagetable_t kvmmake(void) {
    pagetable_t kpgtbl;

    kpgtbl = (pagetable_t)kalloc();
    memset(kpgtbl, 0, PGSIZE);

    #ifdef PLATFORM_QEMU
    kvmmap(kpgtbl, QEMU_VIRT_TEST, QEMU_VIRT_TEST, PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    kvmmap(kpgtbl, QEMU_VIRT_VIRTIO0, QEMU_VIRT_VIRTIO0, 8 * PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    kvmmap(kpgtbl, QEMU_VIRT_UART0, QEMU_VIRT_UART0, PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    #endif

    #ifdef PLATFORM_XIANGSHAN
    kvmmap(kpgtbl, XIANGSHAN_CLINT, XIANGSHAN_CLINT, 16 * PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    kvmmap(kpgtbl, XIANGSHAN_UARTLITE, XIANGSHAN_UARTLITE, PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    #endif

    #ifdef PLATFORM_NEMU
    kvmmap(kpgtbl, NEMU_CLINT, NEMU_CLINT, 16 * PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    kvmmap(kpgtbl, NEMU_UART16550, NEMU_UART16550, PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    #endif

    // map kernel text executable and read only
    kvmmap(kpgtbl, KERNBASE, KERNBASE, (uint64)etext - KERNBASE, RISCV_PTE_R | RISCV_PTE_X);

    // map kernel data and the physical RAM
    kvmmap(kpgtbl, (uint64)etext, (uint64)etext, PHYSTOP - (uint64)etext, RISCV_PTE_R | RISCV_PTE_W);

    // map the trampoline for trap entry and trap exit to highest virtual address in kernel
    kvmmap(kpgtbl, TRAMPOLINE, (uint64)trampoline, PGSIZE, RISCV_PTE_R | RISCV_PTE_X);

    // allocate and map a kernel stack for each process
    proc_mapstacks(kpgtbl);

    return kpgtbl;
}

void kvminit(void) {
    kernel_pt = kvmmake();
}

void kvminithart(void) {
    kvminithart_pagetable(kernel_pt);
}

void kvminithart_pagetable(pagetable_t kpgtbl) {
    sfence_vma();
    #ifdef CONFIG_USE_SV39
    w_satp(MAKE_SATP_SV39(kpgtbl));
    #endif

    #ifdef CONFIG_USE_SV48
    w_satp(MAKE_SATP_SV48(kpgtbl));
    #endif

    #ifdef CONFIG_USE_SV57
    w_satp(MAKE_SATP_SV57(kpgtbl));
    #endif
    sfence_vma();
}

void kvmmap(pagetable_t kpgtbl, uint64 va, uint64 pa, uint64 sz, int perm) {
    if (mappages(kpgtbl, va, sz, pa, perm) != 0) {
        panic("[vm] kvmmap failed to map kernel page");
    }
}

sv39_pte_t* sv39_walk(pagetable_t pagetable, uint64 va, int alloc) {
    if (va > SV39_MAXVA) {
        panic("[vm] sv39_walk, va exceed limit");
    }

    for (int level = 2; level > 0; level = level - 1) {
        sv39_pte_t* pte = &pagetable[PT_IDX(level, va)];
        if (*pte & RISCV_PTE_V) {
            pagetable = (pagetable_t)PTE2PA(*pte);
        } else {
            if (!alloc || (pagetable = (sv39_pte_t*)kalloc()) == 0) {
                return 0;
            }
            memset(pagetable, 0, PGSIZE);
            *pte = PA2PTE(pagetable) | RISCV_PTE_V;
        }
    }
    return &pagetable[PT_IDX(0, va)];
}

sv48_pte_t* sv48_walk(pagetable_t pagetable, uint64 va, int alloc) {
    if (va > SV48_MAXVA) {
        panic("[vm] sv48_walk, va exceed limit");
    }

    for (int level = 3; level > 0; level = level - 1) {
        sv48_pte_t* pte = &pagetable[PT_IDX(level, va)];
        if (*pte & RISCV_PTE_V) {
            pagetable = (pagetable_t)PTE2PA(*pte);
        } else {
            if (!alloc || (pagetable = (sv48_pte_t*)kalloc()) == 0) {
                return 0;
            }
            memset(pagetable, 0, PGSIZE);
            *pte = PA2PTE(pagetable) | RISCV_PTE_V;
        }
    }
    return &pagetable[PT_IDX(0, va)];
}

sv57_pte_t* sv57_walk(pagetable_t pagetable, uint64 va, int alloc) {
    if (va > SV57_MAXVA) {
        panic("[vm] sv57_walk, va exceed limit");
    }

    for (int level = 4; level > 0; level = level - 1) {
        sv57_pte_t* pte = &pagetable[PT_IDX(level, va)];
        if (*pte & RISCV_PTE_V) {
            pagetable = (pagetable_t)PTE2PA(*pte);
        } else {
            if (!alloc || (pagetable = (sv57_pte_t*)kalloc()) == 0) {
                return 0;
            }
            memset(pagetable, 0, PGSIZE);
            *pte = PA2PTE(pagetable) | RISCV_PTE_V;
        }
    }
    return &pagetable[PT_IDX(0, va)];
}

uint64 walkaddr(pagetable_t pagetable, uint64 va) {
    pte_t *pte;
    uint64 pa;

    if (va >= MAXVA)
        return 0;

    pte = walk(pagetable, va, 0);
    if (pte == 0)
        return 0;
    if ((*pte & RISCV_PTE_V) == 0)
        return 0;
    if ((*pte & RISCV_PTE_U) == 0)
        return 0;
    pa = PTE2PA(*pte);
    return pa;
}

int mappages(pagetable_t pagetable, uint64 va, uint64 size, uint64 pa, int perm) {
    uint64 addr, last_addr;
    pte_t* pte;

    if ((va % PGSIZE) != 0) {
        panic("[vm] map pages where the start va is not page aligned");
    }
    if ((size % PGSIZE) != 0) {
        panic("[vm] map pages where the size is not a multiple of page size");
    }
    if (size == 0) {
        panic("[vm] map pages where the size of mapping is 0");
    }

    addr = va; last_addr = va + size - PGSIZE;

    for (;;) {
        if ((pte = walk(pagetable, addr, 1)) == 0) {
            return -1;
        }
        if (*pte & RISCV_PTE_V) {
            panic("[vm] map pages tries to map an already mapped page");
        }
        *pte = PA2PTE(pa) | perm | RISCV_PTE_V | RISCV_PTE_A;
        if (perm & RISCV_PTE_W) {
            *pte |= RISCV_PTE_D;
        }
        if (addr == last_addr) { break; }
        addr = addr + PGSIZE; pa = pa + PGSIZE;
    }
    return 0;
}

pagetable_t uvmcreate(void) {
    pagetable_t pagetable = (pagetable_t)kalloc();
    if (pagetable == NULL) {
        return 0;
    }
    memset((void*)pagetable, 0, PGSIZE);
    return pagetable;
}

// remove npages of mappings starting from va, va must be page aligned, it's okay
// if the mappings don't exist, optionally free the physical memory
void uvmunmap(pagetable_t pagetable, uint64 va, uint64 npages, int do_free) {
    uint64 addr; pte_t* pte;

    if ((va % PGSIZE) != 0) {
        panic("[vm] user virtual memory unmap, base address is not page aligned");
    }

    for (addr = va; addr < va + npages * PGSIZE; addr = addr + PGSIZE) {
        if ((pte = walk(pagetable, addr, 0)) == 0) { continue; /* PT does not exist */ }
        if ((*pte & RISCV_PTE_V) == 0) { continue; /* PTE not valid */ }
        if (do_free) { uint64 pa = PTE2PA(*pte); kfree((void*)pa); }
        *pte = 0;  // clear PTE entry
    }
}

uint64 uvmalloc(pagetable_t pagetable, uint64 oldsz, uint64 newsz, int xperm) {
    char* mem; uint64 addr;
    if (newsz < oldsz) { return oldsz; }
    oldsz = PGROUNDUP(oldsz);
    for (addr = oldsz; addr < newsz; addr = addr + PGSIZE) {
        mem = (char*)kalloc();
        if (mem == NULL) {
            uvmdealloc(pagetable, addr, oldsz);
            return 0;
        }
        memset(mem, 0, PGSIZE);
        if (mappages(pagetable, addr, PGSIZE, (uint64)mem, RISCV_PTE_R | RISCV_PTE_U | xperm) != 0) {
            kfree(mem);
            uvmdealloc(pagetable, addr, oldsz);
            return 0;
        }
    }
    return newsz;
}

uint64 uvmdealloc(pagetable_t pagetable, uint64 oldsz, uint64 newsz) {
    if (newsz >= oldsz) { return oldsz; }
    if (PGROUNDUP(newsz) < PGROUNDUP(oldsz)) {
        uint64 npages = (PGROUNDUP(oldsz) - PGROUNDUP(newsz)) / PGSIZE;
        uvmunmap(pagetable, PGROUNDUP(newsz), npages, 1);
    }
    return newsz;
}

void freewalk(pagetable_t pagetable) {
    for (uint64 i = 0; i < (PGSIZE / sizeof(pte_t)); i = i + 1) {
        pte_t pte = pagetable[i];
        if ((pte & RISCV_PTE_V) && (pte & (RISCV_PTE_R | RISCV_PTE_W | RISCV_PTE_X)) == 0) {
            uint64 child = PTE2PA(pte);
            freewalk((pagetable_t)child);
            pagetable[i] = 0;
        } else if (pte & RISCV_PTE_V) {
            panic("[vm] page table free walk trying to walk on leaf node");
        }
    }
    kfree((void*)pagetable);
}

void uvmfree(pagetable_t pagetable, uint64 sz) {
    if (sz > 0) {
        uvmunmap(pagetable, 0, PGROUNDUP(sz) / PGSIZE, 1);
    }
    freewalk(pagetable);
}

int uvmcopyrange(pagetable_t oldpt, pagetable_t newpt, uint64 start, uint64 end) {
    pte_t* pte; uint64 paddr, i; uint flags; char* mem;

    if (end < start) {
        return -1;
    }
    start = PGROUNDDOWN(start);
    end = PGROUNDUP(end);

    for (i = start; i < end; i = i + PGSIZE) {
        if ((pte = walk(oldpt, i, 0)) == 0) { continue; /* page table entry not allocated */ }
        if ((*pte & RISCV_PTE_V) == 0) { continue; /* page not allocated yet */ }
        paddr = PTE2PA(*pte); flags = PTE_FLAGS(*pte);
        if ((mem = (char*)kalloc()) == NULL) { goto err; }
        memmove(mem, (char*)paddr, PGSIZE);
        if (mappages(newpt, i, PGSIZE, (uint64)mem, flags) != 0) { kfree(mem); goto err; }
    }

    return 0;

err:
    uvmunmap(newpt, start, (i - start) / PGSIZE, 1);
    return -1;
}

int uvmcopy(pagetable_t oldpt, pagetable_t newpt, uint64 sz) {
    return uvmcopyrange(oldpt, newpt, 0, sz);
}

void uvmclear(pagetable_t pagetable, uint64 va) {
    pte_t* pte = walk(pagetable, va, 0);
    if (pte == 0) {
        panic("[vm] user virt memory clear failed to walk page table");
    }
    *pte = *pte & (~RISCV_PTE_U);
}

int ismapped(pagetable_t pagetable, uint64 va) {
    pte_t* pte = walk(pagetable, va, 0);
    if (pte == 0) { return 0; /* page table does not exist */ }
    if (*pte & RISCV_PTE_V) { return 1; /* page table entry valid bit is set*/ }
    return 0;  // default not mapped
}

int copyout(pagetable_t pagetable, uint64 dstva, char* src, uint64 len) {
    uint64 n, va0, pa0; pte_t* pte;

    while (len > 0) {
        va0 = PGROUNDDOWN(dstva);
        if (va0 >= MAXVA) { return -1; }
        pa0 = walkaddr(pagetable, va0);
        if (pa0 == NULL) {
            if ((pa0 = vmfault(pagetable, va0, 0)) == NULL) { return -1; /* PTE alloc failed */ }
        }
        pte = walk(pagetable, va0, 0);
        if ((*pte & RISCV_PTE_W) == 0) { return -1; /* we are in read only page */ }
        n = PGSIZE - (dstva - va0); if (n > len) { n = len; }
        memmove((void *)(pa0 + (dstva - va0)), src, n);
        len = len - n; src = src + n; dstva = va0 + PGSIZE;
    }

    return 0;
}

int copyin(pagetable_t pagetable, char* dst, uint64 srcva, uint64 len) {
    uint64 n, va0, pa0;

    while (len > 0) {
        va0 = PGROUNDDOWN(srcva); pa0 = walkaddr(pagetable, va0);
        if (pa0 == NULL) {
            if ((pa0 = vmfault(pagetable, va0, 0)) == NULL) { return -1; /* PTE alloc failed */ }
        }
        n = PGSIZE - (srcva - va0); if (n > len) { n = len; }
        memmove(dst, (void *)(pa0 + (srcva - va0)), n);
        len = len - n; dst = dst + n; srcva = va0 + PGSIZE;
    }
    return 0;
}

int copyinstr(pagetable_t pagetable, char* dst, uint64 srcva, uint64 max) {
    uint64 n, va0, pa0; int got_null = 0;

    while (got_null == 0 && max > 0) {
        va0 = PGROUNDDOWN(srcva); pa0 = walkaddr(pagetable, va0);
        if (pa0 == NULL) { return -1; /* virtual address not mapped */ }
        n = PGSIZE - (srcva - va0); if (n > max) { n = max; }
        char* p = (char*)(pa0 + (srcva - va0));
        while (n > 0) {
            if (*p == '\0') {
                *dst = '\0'; got_null = 1; break;
            } else {
                *dst = *p;
            }
            --n; --max; p++; dst++;
        }
        srcva = va0 + PGSIZE;
    }
    if (got_null) { return 0; } else { return -1; }
}

uint64 vmfault(pagetable_t pagetable, uint64 va, int read) {
    uint64 mem; struct proc* p = myproc();
    va = PGROUNDDOWN(va);
    pte_t* pte = walk(pagetable, va, 0);

    if (!read && pte != NULL && (*pte & RISCV_PTE_V) != 0 &&
        (*pte & RISCV_PTE_U) != 0 && (*pte & RISCV_PTE_W) != 0) {
        *pte = *pte | RISCV_PTE_D;
        sfence_vma();
        return PTE2PA(*pte);
    }
    if (!((va < p->heap_size) || (va >= p->stack_base && va < p->stack_top))) {
        return 0;
    }
    if (ismapped(pagetable, va)) { return 0; /* already fine*/ }
    mem = (uint64)kalloc(); if (mem == NULL) { return 0; /* out of phys mem */ }
    memset((void*)mem, 0, PGSIZE);
    if (mappages(pagetable, va, PGSIZE, mem, RISCV_PTE_W | RISCV_PTE_U | RISCV_PTE_R) != 0) {
        kfree((void*)mem); return 0; /* failed to map page */
    }
    return mem;
}
