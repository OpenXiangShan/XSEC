// minios mutual exclusion spinlock

// Reference: https://github.com/mit-pdos/xv6-riscv/blob/riscv/kernel/spinlock.c

#include "inc/spinlock.h"
#include "inc/type.h"
#include "inc/riscv.h"
#include "inc/proc.h"

void spinlock_init(struct spinlock* lock, char* name) {
    lock->name = name;  // for debugging
    lock->lock = 0;  // init with not holding the lock
    lock->holding_core = NULL;
    lock->holding_coreid = -1;
}

void spinlock_acquire(struct spinlock* lock) {
    intr_disable_push();  // disable interrupts to avoid deadlock
    if (spinlock_holding(lock)) {
        panic("[spinlock] trying to acquire already holding spinlock");
    }

    // On RISC-V, __atomic_exchange_n turns into an atomic swap:
    //   a5 = 1
    //   s1 = &lk->locked
    //   amoswap.w.aq a5, a5, (s1)
    //
    // Passing __ATOMIC_ACQUIRE to __atomic_exchange_n tells
    // the C compiler and the processor to not move loads or stores
    // past this point, to ensure that the critical section's memory
    // references happen strictly after the lock is acquired.
    while (__atomic_exchange_n(&lock->lock, 1, __ATOMIC_ACQUIRE) != 0)
        ;

    // Record info about lock acquisition for holding() and debugging.
    lock->holding_core = mycpu();
    lock->holding_coreid = (coreid_t)r_tp();
}

void spinlock_release(struct spinlock* lock) {
    if (!spinlock_holding(lock)) {
        panic("[spinlock] trying to release a free spinlock");
    }

    lock->holding_core = NULL;
    lock->holding_coreid = -1;

    // Release the lock, equivalent to lk->locked = 0.
    //
    // This code doesn't use a C assignment, since the C standard
    // implies that an assignment might be implemented with
    // multiple store instructions.
    //
    // On RISC-V, __atomic_store_n turns into a single atomic store:
    //   s1 = &lk->locked
    //   sw zero,0(s1)
    //
    // The __ATOMIC_RELEASE argument to __atomic_store_n tells the
    // the C compiler and the CPU to not move loads or stores past
    // this point, to ensure that all the stores in the critical
    // section are visible to other CPUs before the lock is released,
    // and that loads in the critical section occur strictly before
    // the lock is released.
    //
    // On RISC-V, this generates a fence instruction before the store:
    //   fence rw,w
    __atomic_store_n(&lock->lock, 0, __ATOMIC_RELEASE);

    intr_disable_pop();  // pop intena to re-enable interrupts
}

int spinlock_holding(struct spinlock* lock) {
    return (lock->lock) && (lock->holding_core == mycpu());
}

void intr_disable_push(void) {
    int old = intr_get();
    intr_off();
    if (mycpu()->noff == 0)
        mycpu()->intena = old;
    mycpu()->noff += 1;
}

void intr_disable_pop(void) {
    struct cpu *c = mycpu();
    if (intr_get())
        panic("[spinlock] pop inter disable when intr is enabled");
    if (c->noff < 1)
        panic("[spinlock] pop when intr disable count is less than 1");
    c->noff -= 1;  // reduce the intr disable count
    if (c->noff == 0 && c->intena) {
        // if after the pop, intr disable count is 0 and intr is
        // previously turned on, re-enable intr
        intr_on();
    }
}
