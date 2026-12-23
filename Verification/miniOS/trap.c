// Trap handling for minios.

#include "inc/proc.h"
#include "inc/riscv.h"
#include "inc/syscall.h"
#include "inc/trap.h"
#include "inc/type.h"
#include "inc/vm.h"

#define SCAUSE_USER_ECALL      8
#define SCAUSE_SUPERVISOR_ECALL 9
#define SCAUSE_INST_PAGE_FAULT 12
#define SCAUSE_LOAD_PAGE_FAULT 13
#define SCAUSE_STORE_PAGE_FAULT 15

extern char trampoline[];
extern char uservec[];
extern char kernelvec[];

void trapinithart(void) {
    w_stvec((uint64)kernelvec);
    w_sie(r_sie() | RISCV_SIE_SSIE);
}

static int is_page_fault(uint64 scause) {
    return scause == SCAUSE_INST_PAGE_FAULT ||
           scause == SCAUSE_LOAD_PAGE_FAULT ||
           scause == SCAUSE_STORE_PAGE_FAULT;
}

static int handle_interrupt(uint64 scause) {
    if ((scause & RISCV_SCAUSE_INTERRUPT_BIT) == 0) {
        return 0;
    }

    switch (scause & RISCV_SCAUSE_CODE_MASK) {
    case RISCV_SCAUSE_S_SOFTWARE:
        w_sip(r_sip() & ~RISCV_SIP_SSIP);
        return 1;
    default:
        return 0;
    }
}

void kerneltrap(void) {
    uint64 sepc = r_sepc();
    uint64 sstatus = r_sstatus();
    uint64 scause = r_scause();

    if ((sstatus & RISCV_SSTATUS_SPP) == 0) {
        panic("[trap] kerneltrap from user mode");
    }

    if (handle_interrupt(scause)) {
        w_sepc(sepc);
        w_sstatus(sstatus);
        return;
    }

    if (scause == SCAUSE_SUPERVISOR_ECALL) {
        panic("[trap] unexpected kernel ecall");
    }

    panic("[trap] unexpected kernel trap");
}

void usertrap(void) {
    uint64 scause;
    struct proc* p = myproc();

    if ((r_sstatus() & RISCV_SSTATUS_SPP) != 0) {
        panic("[trap] usertrap not from user mode");
    }

    w_stvec((uint64)kernelvec);
    p->tf->epc = r_sepc();

    scause = r_scause();
    if (scause == SCAUSE_USER_ECALL) {
        if (killed(p)) {
            kexit(-1);
        }
        p->tf->epc = p->tf->epc + 4;
        syscall();
    } else if (handle_interrupt(scause)) {
        yield();
    } else if (is_page_fault(scause)) {
        if (vmfault(p->pt, r_stval(), scause == SCAUSE_LOAD_PAGE_FAULT) == 0) {
            setkilled(p);
        }
    } else {
        setkilled(p);
    }

    if (killed(p)) {
        kexit(-1);
    }

    userret_to_trampoline();
}

void prepare_return(void) {
    uint64 x;
    struct proc* p = mycpu()->curr_proc;

    intr_off();

    w_stvec(TRAMPOLINE + (uservec - trampoline));

    p->tf->kernel_satp = r_satp();
    p->tf->kernel_sp = p->kstack + PGSIZE;
    p->tf->kernel_trap = (uint64)usertrap;
    p->tf->kernel_hartid = r_tp();

    x = r_sstatus();
    x &= ~RISCV_SSTATUS_SPP;
    x &= ~RISCV_SSTATUS_FS_MASK;
    x |= RISCV_SSTATUS_FS_DIRTY;
    x |= RISCV_SSTATUS_SPIE;
    w_sstatus(x);

    w_sepc(p->tf->epc);
}
