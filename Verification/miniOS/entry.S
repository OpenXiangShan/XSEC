#include "inc/params.h"

.section .text.entry
.globl _entry
_entry:
    csrr t0, mhartid
    mv tp, t0
    la sp, boot_stack_top
    slli t0, t0, 12
    sub sp, sp, t0

    call timerinit

    la t0, supervisor_entry
    csrw mepc, t0
    li t0, 0x1800
    csrc mstatus, t0
    li t0, 0x800
    csrs mstatus, t0
    li t0, 0xffff
    csrw medeleg, t0
    # Delegate supervisor/user interrupts, but keep machine timer interrupts
    # in M-mode so timervec can re-arm mtimecmp and notify S-mode via SSIP.
    li t0, 0xffff
    li t1, ~(1 << 7)
    and t0, t0, t1
    csrw mideleg, t0
    csrw sie, zero
    li t0, -1
    csrw pmpaddr0, t0
    li t0, 0x0f
    csrw pmpcfg0, t0
    mret

timerinit:
    # Program the per-hart machine timer. The M-mode timer interrupt is not
    # delegated; the handler below converts it into an S-mode software interrupt.
#if defined(PLATFORM_XIANGSHAN)
    li t0, 0x3800bff8
#elif defined(PLATFORM_NEMU)
    li t0, 0x3800bff8
#else
    li t0, 0x0200bff8
#endif
    ld t1, 0(t0)
#ifdef PLATFORM_SPIKE
    # Spike's CLINT clock is instruction-driven: with 32 harts, a large QEMU
    # interval can defer preemption for billions of simulated instructions.
    li t2, 1000
#elif defined(PLATFORM_XIANGSHAN) || defined(PLATFORM_NEMU)
    li t2, 0x800
#else
    li t2, 1000000
#endif
    add t1, t1, t2

    csrr t3, mhartid
#if defined(PLATFORM_XIANGSHAN)
    li t0, 0x38004000
#elif defined(PLATFORM_NEMU)
    li t0, 0x38004000
#else
    li t0, 0x02004000
#endif
    slli t4, t3, 3
    add t0, t0, t4
    sd t1, 0(t0)

    la t1, timer_scratch
    li t4, 40
    mul t3, t3, t4
    add t1, t1, t3
    sd t0, 24(t1)
    sd t2, 32(t1)
    csrw mscratch, t1

    la t0, timervec
    csrw mtvec, t0
    li t0, (1 << 7)
    csrs mie, t0
    ret

.align 4
timervec:
    csrrw a0, mscratch, a0
    sd a1, 0(a0)
    sd a2, 8(a0)
    sd a3, 16(a0)

    ld a1, 24(a0)
    ld a2, 32(a0)
    ld a3, 0(a1)
    add a3, a3, a2
    sd a3, 0(a1)

    li a1, 2
    csrs sip, a1

    ld a3, 16(a0)
    ld a2, 8(a0)
    ld a1, 0(a0)
    csrrw a0, mscratch, a0
    mret

supervisor_entry:
    call main
1:
    wfi
    j 1b

.section .bss.stack
.align 12
.globl boot_stack
boot_stack:
    .space 4096 * NCPU
.globl boot_stack_top
boot_stack_top:

.section .bss
.align 3
timer_scratch:
    .space 40 * NCPU

.section .tohost, "aw", @progbits
.align 6
.globl tohost
tohost:
    .dword 0
.globl fromhost
fromhost:
    .dword 0
