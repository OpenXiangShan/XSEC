#include "inc/syscall.h"

.macro SYSCALL name, num
.globl \name
\name:
    li a7, \num
    ecall
    ret
.endm

SYSCALL fork, SYS_fork
SYSCALL exit, SYS_exit
SYSCALL wait, SYS_wait
SYSCALL read, SYS_read
SYSCALL kill, SYS_kill
SYSCALL sbrk, SYS_sbrk
SYSCALL exec, SYS_exec
SYSCALL execv, SYS_execv
SYSCALL open, SYS_open
SYSCALL write, SYS_write
SYSCALL close, SYS_close
SYSCALL dup, SYS_dup
SYSCALL pipe, SYS_pipe
SYSCALL getdents, SYS_getdents
SYSCALL chdir, SYS_chdir
SYSCALL getcwd, SYS_getcwd
SYSCALL unlink, SYS_unlink
SYSCALL mmap, SYS_mmap
SYSCALL munmap, SYS_munmap
SYSCALL getprocinfo, SYS_getprocinfo
