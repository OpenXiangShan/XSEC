// minios mutual exclusion sleeplock

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/sleeplock.c

#include "inc/spinlock.h"
#include "inc/sleeplock.h"
#include "inc/proc.h"

void sleeplock_init(struct sleeplock* lock, char* name) {
    spinlock_init(&lock->lk, "spinlock inside the sleeplock");
    lock->name = name;
    lock->lock = 0;
    lock->holding_proc = NULL;
    lock->holding_pid = 0;
}

void sleeplock_acquire(struct sleeplock* lock) {
    for (;;) {
        spinlock_acquire(&lock->lk);
        if (!lock->lock) {
            lock->lock = 1;
            lock->holding_proc = myproc();
            lock->holding_pid = lock->holding_proc ? lock->holding_proc->pid : 0;
            spinlock_release(&lock->lk);
            return;
        }
        spinlock_release(&lock->lk);
    }
}

void sleeplock_release(struct sleeplock* lock) {
    spinlock_acquire(&lock->lk);
    lock->lock = 0;
    lock->holding_proc = NULL;
    lock->holding_pid = 0;
    spinlock_release(&lock->lk);
}

int  sleeplock_holding(struct sleeplock* lock) {
    int res;
    spinlock_acquire(&lock->lk);
    struct proc* p = myproc();
    res = lock->lock && p && (lock->holding_pid == (pid_t)p->pid);
    spinlock_release(&lock->lk);
    return res;
}
