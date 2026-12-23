#include "inc/platform.h"
#include "inc/type.h"

#define UARTLITE_MMIO     0x40600000UL
#define UARTLITE_RX_FIFO  0x0
#define UARTLITE_TX_FIFO  0x4
#define UARTLITE_STAT_REG 0x8
#define UARTLITE_CTRL_REG 0xc

#define UARTLITE_RST_FIFO 0x03
#define UARTLITE_TX_FULL  0x08
#define UARTLITE_RX_VALID 0x01

#define UART_REG(off) ((volatile uchar*)(UARTLITE_MMIO + (off)))

static uchar uart_read(uint64 off) {
    return *UART_REG(off);
}

static void uart_write(uint64 off, uchar val) {
    *UART_REG(off) = val;
}

void platform_init(void) {
    uart_write(UARTLITE_CTRL_REG, UARTLITE_RST_FIFO);
}

void platform_putchar(int ch) {
    if (ch == '\n') {
        platform_putchar('\r');
    }
    while ((uart_read(UARTLITE_STAT_REG) & UARTLITE_TX_FULL) != 0) {
        ;
    }
    uart_write(UARTLITE_TX_FIFO, (uchar)ch);
}

int platform_getchar(void) {
    if ((uart_read(UARTLITE_STAT_REG) & UARTLITE_RX_VALID) == 0) {
        return -1;
    }
    return uart_read(UARTLITE_RX_FIFO);
}

void platform_halt(int code) {
    (void)code;
    for (;;) {
        asm volatile("wfi");
    }
}
