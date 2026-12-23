#include "inc/platform.h"
#include "inc/spinlock.h"
#include "inc/type.h"

extern volatile uint64 tohost;
extern volatile uint64 fromhost;

static struct spinlock htif_lock;
static int console_buf = -1;
static int console_read_pending;

#define TOHOST_CMD(dev, cmd, payload) \
    (((uint64)(dev) << 56) | ((uint64)(cmd) << 48) | ((uint64)(payload) & 0x0000ffffffffffffUL))
#define FROMHOST_DEV(value)  ((uint64)(value) >> 56)
#define FROMHOST_CMD(value)  (((uint64)(value) << 8) >> 56)
#define FROMHOST_DATA(value) (((uint64)(value) << 16) >> 16)

static int htif_check_console_response(void) {
    uint64 fh = fromhost;

    if (fh == 0) {
        return 0;
    }
    if (FROMHOST_DEV(fh) == 1 && FROMHOST_CMD(fh) == 0) {
        uint64 data = FROMHOST_DATA(fh);
        fromhost = 0;
        console_read_pending = 0;
        if (data & 0x100) {
            console_buf = (int)(data & 0xff);
        }
        return 1;
    }
    return 0;
}

void platform_init(void) {
    spinlock_init(&htif_lock, "spike htif");
}

void platform_htif_acquire(void) {
    spinlock_acquire(&htif_lock);
}

void platform_htif_release(void) {
    spinlock_release(&htif_lock);
}

void platform_htif_send_locked(uint64 dev, uint64 cmd, uint64 payload) {
    while (tohost != 0) {
        htif_check_console_response();
    }
    asm volatile("fence rw, rw" ::: "memory");
    tohost = TOHOST_CMD(dev, cmd, payload);
    asm volatile("fence rw, rw" ::: "memory");
}

uint64 platform_htif_wait_response_locked(uint64 dev, uint64 cmd) {
    for (;;) {
        uint64 fh = fromhost;

        if (fh == 0) {
            continue;
        }
        asm volatile("fence rw, rw" ::: "memory");
        if (FROMHOST_DEV(fh) == dev && FROMHOST_CMD(fh) == cmd) {
            uint64 data = FROMHOST_DATA(fh);
            fromhost = 0;
            return data;
        }
        if (!htif_check_console_response()) {
            fromhost = 0;
        }
    }
}

void platform_putchar(int ch) {
    platform_htif_acquire();
    platform_htif_send_locked(1, 1, (uchar)ch);
    platform_htif_release();
}

int platform_getchar(void) {
    int ch = -1;

    platform_htif_acquire();
    htif_check_console_response();
    if (console_buf >= 0) {
        ch = console_buf;
        console_buf = -1;
    }
    if (!console_read_pending) {
        platform_htif_send_locked(1, 0, 0);
        console_read_pending = 1;
    }
    platform_htif_release();
    return ch;
}

void platform_halt(int code) {
    tohost = ((uint64)code << 1) | 1;
    for (;;) {
        asm volatile("wfi");
    }
}
