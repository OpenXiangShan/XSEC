#include "inc/platform.h"
#include "inc/type.h"

// Matches OpenXiangShan/NEMU riscv64-pa_defconfig.
#define NEMU_UART16550_MMIO 0x310b0000UL
#define NEMU_UART16550_SHIFT 2
#define NEMU_UART16550_RHR  0
#define NEMU_UART16550_THR  0
#define NEMU_UART16550_LSR  5

#define LSR_RX_READY     0x01
#define LSR_TX_READY     0x20

static uint64 serial_reg(uint64 reg) {
    return NEMU_UART16550_MMIO + (reg << NEMU_UART16550_SHIFT);
}

static uchar serial_read(uint64 off) {
    return *(volatile uchar*)serial_reg(off);
}

static void serial_write(uint64 off, uchar val) {
    *(volatile uchar*)serial_reg(off) = val;
}

void platform_init(void) {
}

void platform_putchar(int ch) {
    if (ch == '\n') {
        platform_putchar('\r');
    }
    serial_write(NEMU_UART16550_THR, (uchar)ch);
}

int platform_getchar(void) {
    if ((serial_read(NEMU_UART16550_LSR) & LSR_RX_READY) == 0) {
        return -1;
    }
    return serial_read(NEMU_UART16550_RHR);
}

void platform_halt(int code) {
    asm volatile("mv a0, %0; .word 0x0000006b" : : "r"(code) : "a0");
    for (;;) {
        asm volatile("wfi");
    }
}
