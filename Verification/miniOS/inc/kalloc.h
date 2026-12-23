// Header for minios physical memory allocation

#ifndef MINIOS_KALLOC_H_
#define MINIOS_KALLOC_H_

// allocate a physical frame (page) size is 4096 bytes
void* kalloc(void);

// free a page, size is 4096 bytes, requires the address to be page aligned
void  kfree(void* pa);

// increment the reference count for an allocated physical page
void  kref(void* pa);

// initialize the physical frame (page) allocator, this should only be called
// when the minios starts and should not be called twice
void  kinit(void);

#endif  // MINIOS_KALLOC_H_
