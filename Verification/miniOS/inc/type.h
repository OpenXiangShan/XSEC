// Define some common data type for the minios

#ifndef MINIOS_TYPE_H_
#define MINIOS_TYPE_H_

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/types.h

typedef unsigned int uint;
typedef unsigned short ushort;
typedef unsigned char uchar;

typedef unsigned char uint8;
typedef unsigned short uint16;
typedef unsigned int uint32;
typedef unsigned long uint64;

typedef char sint8;
typedef short sint16;
typedef int sint32;
typedef long sint64;

typedef uint64 pid_t;
typedef uint64 coreid_t;
typedef uint64 vaddr_t;
typedef uint64 paddr_t;
typedef uint64 sv39_pte_t;
typedef uint64 sv48_pte_t;
typedef uint64 sv57_pte_t;
typedef uint64 pte_t;

typedef uint64* pagetable_t;  // on a 4KB page, each page has 512 PTEs

#define NULL 0

#include "mem.h"
#include "kprintf.h"

#endif  // MINIOS_TYPE_H_
