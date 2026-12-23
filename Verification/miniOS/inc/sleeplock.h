// Define minios sleeplock data structure

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/sleeplock.h

#ifndef MINIOS_SLEEPLOCK_H_
#define MINIOS_SLEEPLOCK_H_

#include "type.h"
#include "spinlock.h"

struct sleeplock {
    uint lock;
    struct spinlock lk;  // to protect the lock field of this sleeplock
    char* name;
    struct proc* holding_proc;
    pid_t holding_pid;
};

void sleeplock_init(struct sleeplock* lock, char* name);
void sleeplock_acquire(struct sleeplock* lock);
void sleeplock_release(struct sleeplock* lock);
int  sleeplock_holding(struct sleeplock* lock);

#endif  // MINIOS_SLEEPLOCK_H_
