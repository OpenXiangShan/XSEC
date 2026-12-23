// physical memory allocator

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/kalloc.c

#include "inc/type.h"
#include "inc/spinlock.h"
#include "inc/riscv.h"
#include "inc/kalloc.h"

void freerange(void* pa_start, void* pa_end);
extern char end[];  // first address after kernel code, use link script to set it

struct free_list_node {
    struct free_list_node* next;
};

struct {
    struct spinlock kmem_lock;
    struct free_list_node* free_list;
    ushort refcnt[PHYSTOP / PGSIZE];
} kmem;

void kinit(void) {
    spinlock_init(&kmem.kmem_lock, "physical memory allocator lock");
    freerange(end, (void*)PHYSTOP);
}

void freerange(void* pa_start, void* pa_end) {
    char* p;
    p = (char*)PGROUNDUP((uint64)pa_start);
    for (; p + PGSIZE <= (char*)pa_end; p = p + PGSIZE) {
        kfree(p);
    }
}

void kfree(void* pa) {
    struct free_list_node* curr;
    if (((uint64)pa % PGSIZE) != 0 || (char *)pa < end || (uint64)pa >= PHYSTOP) {
        panic("[kfree] invalid argument");
    }

    spinlock_acquire(&kmem.kmem_lock);
    ushort* ref = &kmem.refcnt[(uint64)pa / PGSIZE];
    if (*ref > 1) {
        *ref = *ref - 1;
        spinlock_release(&kmem.kmem_lock);
        return;
    }
    *ref = 0;
    spinlock_release(&kmem.kmem_lock);

    // to help catch dangling ref bugs
    memset(pa, 1, PGSIZE);

    curr = (struct free_list_node*)pa;

    spinlock_acquire(&kmem.kmem_lock);
    curr->next = kmem.free_list;
    kmem.free_list = curr;
    spinlock_release(&kmem.kmem_lock);
}

void kref(void* pa) {
    if (((uint64)pa % PGSIZE) != 0 || (char *)pa < end || (uint64)pa >= PHYSTOP) {
        panic("[kref] invalid argument");
    }

    spinlock_acquire(&kmem.kmem_lock);
    if (kmem.refcnt[(uint64)pa / PGSIZE] == 0) {
        spinlock_release(&kmem.kmem_lock);
        panic("[kref] free page");
    }
    kmem.refcnt[(uint64)pa / PGSIZE] = kmem.refcnt[(uint64)pa / PGSIZE] + 1;
    spinlock_release(&kmem.kmem_lock);
}

void* kalloc(void) {
    struct free_list_node* curr;
    spinlock_acquire(&kmem.kmem_lock);
    curr = kmem.free_list;
    if (curr != NULL) {
        kmem.free_list = curr->next;
        kmem.refcnt[(uint64)curr / PGSIZE] = 1;
    }
    spinlock_release(&kmem.kmem_lock);
    if (curr) {
        memset((char*)curr, 5, PGSIZE);
    }
    return (void*)curr;
}
