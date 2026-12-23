// Header for minios process management

#ifndef MINIOS_PROC_H_
#define MINIOS_PROC_H_

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/proc.h

#include "type.h"
#include "params.h"
#include "spinlock.h"
#include "riscv.h"
#include "file.h"
#include "fs.h"

#define NVMA 16

struct vma {
    int used;
    uint64 addr;
    uint64 len;
    int prot;
    int flags;
    uint64 file_offset;
    struct file* file;
};

// Saved registers for kernel context switch
struct context {
    uint64 ra;
    uint64 sp;

    uint64 s0;
    uint64 s1;
    uint64 s2;
    uint64 s3;
    uint64 s4;
    uint64 s5;
    uint64 s6;
    uint64 s7;
    uint64 s8;
    uint64 s9;
    uint64 s10;
    uint64 s11;
};

// CPU state
struct cpu {
    struct proc* curr_proc;  // current process installed on the CPU
    struct context context;  // swtch() here to enter scheduler()
    int noff;                // Depth of intr_disable_push() nesting
    int intena;              // Were intr previously enabled
};

extern struct cpu cpus[NCPU];
static inline struct cpu* mycpu(void) { return &cpus[r_tp()]; }

struct trapframe {
    uint64 kernel_satp;    // kernel page table
    uint64 kernel_sp;      // top of process' kernel stack
    uint64 kernel_trap;    // usertrap()
    uint64 epc;            // saved user program counter
    uint64 kernel_hartid;  // saved kernel tp
    uint64 ra;
    uint64 sp;
    uint64 gp;
    uint64 tp;
    uint64 t0;
    uint64 t1;
    uint64 t2;
    uint64 s0;
    uint64 s1;
    uint64 a0;
    uint64 a1;
    uint64 a2;
    uint64 a3;
    uint64 a4;
    uint64 a5;
    uint64 a6;
    uint64 a7;
    uint64 s2;
    uint64 s3;
    uint64 s4;
    uint64 s5;
    uint64 s6;
    uint64 s7;
    uint64 s8;
    uint64 s9;
    uint64 s10;
    uint64 s11;
    uint64 t3;
    uint64 t4;
    uint64 t5;
    uint64 t6;
    uint64 f[32];
    uint64 fcsr;
};

enum PROCSTATE { PCB_UNUSED, PCB_EMBRYO, PCB_SLEEPING, PCB_RUNNABLE, PCB_RUNNING, PCB_ZOMBIE };

// per process state, might be installed on one CPU core
struct proc {
    struct spinlock proc_lock;

    // To prevent data race, hold proc_lock while modifying the following
    enum PROCSTATE state;
    void* sleep_on_chan;  // if not NULL, means this proc is sleeping on this channel
    int killed;
    int exit_state;  // exit state of the process, read by parent process;
    int pid;

    // When accessing the parent, must hold the process table lock
    struct proc* parent_proc;  // points to the parent process of this proc

    // The followings are not going to be accessed by other processes
    uint64 kstack;   // virtual address of this process' kernel stack
    uint64 kstack_pa; // physical page backing this process' kernel stack
    uint64 vm_size;  // low user memory size, including program image and heap
    uint64 heap_start;
    uint64 heap_size;
    uint64 stack_base;  // lowest virtual address in the reserved user stack range
    uint64 stack_top;   // one byte above the reserved user stack range
    pagetable_t pt;  // user page table
    struct trapframe* tf;
    struct context ctx;
    struct file* proc_ftab[NOFILE];
    struct vma vmas[NVMA];
    struct inode* cwd;  // current working directory
    char name[PROC_NAME_LEN]; // debugging - process' name
};

// returns the PCB entry of the current running proc on the current CPU
struct proc* myproc(void);
void proc_chcwd(struct proc* p, struct inode* cwd);
void proc_mmap_reset(struct proc* p);

// atomically release the lock, set the current process to sleep on chan
void sleep(void* chan, struct spinlock* lock);

// wake up all processes that's sleeping on chan
void wakeup(void* chan);

// allocate a page for each process' kernel stack, mao it high in memory, followed
// by an invalid guard page
void proc_mapstacks(pagetable_t kpgtbl);

// initialize the global process table, should ONLY be called by the bootstrap
// core by only once
void proc_init(void);

// create a user page table for a given process, with no user memory, but with
// trampoline and trapframe pages
pagetable_t proc_pagetable(struct proc* p);

// free a process' page table, and free the physical memory it refers to
void proc_freepagetable(pagetable_t pagetable, uint64 sz, uint64 stack_base, uint64 stack_top);

// set up the first user process, this function should ONLY be called by the
// bootstrap core EXACTLY ONCE!!!
void userinit(void);

// grow or shrink user heap by n bytes, return old break on success or -1 on failure
uint64 growproc(int n);
uint64 kmmap(uint64 addr, uint64 length, int prot, int flags, int fd, uint64 offset);
int kmunmap(uint64 addr, uint64 length);

// per CPU scheduler, each cpu calles scheduler after setting itself up, never
// returns, loops: chose a runnable proc -> swtch to start running that proc ->
// eventually that proc transfers control via swtch back to the scheduler
void scheduler(void);

// switch context, written in assembly, swtch.S
void swtch(struct context* old, struct context* new);

// switch to scheduler, must hold only process control block entry lock, and have
// changed the process state (not running), saves and restores intena because intena
// is a property of this kernel thread, not this CPU
void sched(void);

// give up the CPU for one scheduling round
void yield(void);

// child return point from forkret() or usertrap().
void userret_to_trampoline(void);

// a fork child's very first scheduling by scheduler() will swtch to forkret
void forkret(void);

// fork from parent process
int kfork(void);

// exit the current process, does not return, remain in zombie state until
// parent process clean up via wait system call
void kexit(int status);

// wait for a child process to exit and return its pid, return -1 if proc
// has no children, store exit state to addr
int kwait(uint64 addr);

// replace the current process image with a raw user binary from the file system
int kexec(char* path);
int kexecv(char* path, char argv[][128], int argc);

// kill the process with the given pid, the killed proc won't exit until
// it tries to return to user space
int kkill(int pid);

// set a proc as killed (killed field is set to 1)
void setkilled(struct proc* p);

// return nonzero if the process p is marked as killed
int killed(struct proc* p);

#endif  // MINIOS_PROC_H_
