// Define minios spinlock data structure

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/spinlock.h

#ifndef MINIOS_SPINLOCK_H_
#define MINIOS_SPINLOCK_H_

#include "type.h"

struct spinlock {
    uint lock;
    char* name;
    struct cpu* holding_core;
    coreid_t holding_coreid;
};

void spinlock_init(struct spinlock* lock, char* name);
void spinlock_acquire(struct spinlock* lock);
void spinlock_release(struct spinlock* lock);
int  spinlock_holding(struct spinlock* lock);

void intr_disable_push(void);
void intr_disable_pop(void);

#endif  //  MINIOS_SPINLOCK_H_
