// Header for minios (virtual) memory management

#ifndef MINIOS_VM_H_
#define MINIOS_VM_H_

#include "type.h"

extern pagetable_t kernel_pt;

// initialize the kernel page tables, shared by all cores, this function
// should only be called by the bootstrap core of the os only once
void kvminit(void);

// build a kernel page table. The caller owns the returned page table.
pagetable_t kvmmake(void);

// switch the current cpu's hardware page table register to the kernel page
// table, enable paging (virtual memory, page table walk, etc.) on that cpu,
// this function should only be called after kvminit so there is a valid kernel
// page table
void kvminithart(void);

// switch the current cpu's hardware page table register to the provided kernel
// page table.
void kvminithart_pagetable(pagetable_t kpgtbl);

// add a mapping to the kernel page table, this function should only be used
// when booting, does not flush TLB or enable paging
void kvmmap(pagetable_t kpgtbl, uint64 va, uint64 pa, uint64 sz, int perm);

// create page table entries for virtual addresses starting at va that refer
// to physical address starting at pa. va and size must be page aligned, return
// 0 on success, -1 if page table walk function can't allocate a needed page
// table page, this function can be used by both kernel space and user space
int mappages(pagetable_t pagetable, uint64 va, uint64 size, uint64 pa, int perm);

// return the PTE for va in the configured paging mode, allocating intermediate
// page-table pages when alloc is nonzero
pte_t* walk(pagetable_t pagetable, uint64 va, int alloc);

// create an empty user page table, returns 0 if out of memory
pagetable_t uvmcreate(void);

// allocate page table entries and physical memory to grow a process from oldsz
// to newsz, which need not be page aligned, return new size or 0 on error
uint64 uvmalloc(pagetable_t pagetable, uint64 oldsz, uint64 newsz, int xperm);

// deallocate user pages to bring the process size from oldsz to newsz, oldsz and
// new sz need not be page aligned, nor does newsz need to be less than oldsz,
// oldsz can be larger than the actual process size, returns the new process size
uint64 uvmdealloc(pagetable_t pagetable, uint64 oldsz, uint64 newsz);

// given a parent process' page table, copy its memory into a child page table, copies
// both the page table and the physical memory, returns 0 on success, -1 on failure,
// frees any allocated pages on failure
int uvmcopy(pagetable_t oldpt, pagetable_t newpt, uint64 sz);

// copy mapped user pages in [start, end) from oldpt into newpt
int uvmcopyrange(pagetable_t oldpt, pagetable_t newpt, uint64 start, uint64 end);

// free user memory pages, then free page table pages
void uvmfree(pagetable_t pagetable, uint64 sz);

// remove npages of mappings starting from va, va must be page aligned, it;s okay if the
// mappings don't exist, optionally free the physical memory
void uvmunmap(pagetable_t pagetable, uint64 va, uint64 npages, int do_free);

// mark a page table entry invalid for user access, used by exec for the user stack guard
// page
void uvmclear(pagetable_t pagetable, uint64 va);

// return the address of the page table entry in page table pagetable that coresponds
// to virtual address va, if alloc != 0, create any required page table pages, this will
// assume the sv39 page scheme
sv39_pte_t* sv39_walk(pagetable_t pagetable, uint64 va, int alloc);

// return the address of the page table entry in page table pagetable that coresponds
// to virtual address va, if alloc != 0, create any required page table pages, this will
// assume the sv48 page scheme
sv48_pte_t* sv48_walk(pagetable_t pagetable, uint64 va, int alloc);

// return the address of the page table entry in page table pagetable that coresponds
// to virtual address va, if alloc != 0, create any required page table pages, this will
// assume the sv57 page scheme
sv57_pte_t* sv57_walk(pagetable_t pagetable, uint64 va, int alloc);

// look up a virtual address, return the physical addres,, or 0 if not mapped, can only
// be used to look up user pages
uint64 walkaddr(pagetable_t pagetable, uint64 va);

// copy from kernel to user, copy len bytes from src to virtual address destva in a given
// page table, return 0 on success, -1 on error
int copyout(pagetable_t pagetable, uint64 dstva, char* src, uint64 len);

// copy from user to kernel, copy len bytes to dest from virtual address srcva in a given
// page table, return 0 on success, -1 on error
int copyin(pagetable_t pagetable, char* dst, uint64 srcva, uint64 len);

// copy a null terminated string from user to kernel, copy bytes to dst from virtual address
// srcva in a given page table, until a '\0' or max, return 0 on success, -1 on error
int copyinstr(pagetable_t pagetable, char* dst, uint64 srcva, uint64 max);

// return 1 if the va is mapped in the page table, 0 otherwise
int ismapped(pagetable_t pagetable, uint64 va);

// allocate and map user memory if process is referencing a page that was lazily allocated in
// sys_sbrk(), returns 0 if va is invalid or already mapped, or if out of physical memory, and
// physical address if successful
uint64 vmfault(pagetable_t pagetable, uint64 va, int read);

#endif  // MINIOS_VM_H_
