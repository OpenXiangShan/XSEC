// System call numbers and dispatcher interface for minios.

#ifndef MINIOS_SYSCALL_H_
#define MINIOS_SYSCALL_H_

#define SYS_fork  1
#define SYS_exit  2
#define SYS_wait  3
#define SYS_exec  4
#define SYS_read  5
#define SYS_kill  6
#define SYS_sbrk  7
#define SYS_open  15
#define SYS_write 16
#define SYS_close 21
#define SYS_dup   22
#define SYS_pipe  23
#define SYS_execv 24
#define SYS_getdents 25
#define SYS_chdir 26
#define SYS_getcwd 27
#define SYS_unlink 28
#define SYS_mmap 29
#define SYS_munmap 30
#define SYS_getprocinfo 450

#ifndef __ASSEMBLER__
#include "type.h"

struct procinfo {
    int pid;
    int cpu_id;
    int state;
    int killed;
    uint64 heap_start;
    uint64 heap_size;
    uint64 stack_base;
    uint64 stack_top;
    uint64 vm_size;
    int open_files;
};

void syscall(void);
#endif

#endif  // MINIOS_SYSCALL_H_
