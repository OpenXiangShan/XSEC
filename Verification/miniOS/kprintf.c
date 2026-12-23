#include <stdarg.h>

#include "inc/kprintf.h"
#include "inc/platform.h"
#include "inc/spinlock.h"
#include "inc/type.h"

static struct spinlock kprintf_lock;
static int kprintf_lock_ready;

static void kputc(int ch) {
    platform_putchar(ch);
}

static void kputs(const char* s) {
    if (s == NULL) {
        s = "(null)";
    }
    while (*s != '\0') {
        kputc(*s++);
    }
}

static void kprintuint(uint64 n, int base, int sign) {
    char buf[32];
    int i = 0;
    int negative = 0;

    if (sign && (sint64)n < 0) {
        negative = 1;
        n = (uint64)(-(sint64)n);
    }

    do {
        int digit = n % (uint64)base;
        buf[i++] = digit < 10 ? '0' + digit : 'a' + digit - 10;
        n = n / (uint64)base;
    } while (n != 0);

    if (negative) {
        kputc('-');
    }
    while (i > 0) {
        kputc(buf[--i]);
    }
}

static void vkprintf(char* fmt, va_list ap) {
    for (; *fmt != '\0'; fmt++) {
        int longarg = 0;

        if (*fmt != '%') {
            kputc(*fmt);
            continue;
        }

        fmt++;
        if (*fmt == 'l') {
            longarg = 1;
            fmt++;
            if (*fmt == 'l') {
                fmt++;
            }
        }

        switch (*fmt) {
        case '\0':
            kputc('%');
            return;
        case '%':
            kputc('%');
            break;
        case 'c':
            kputc(va_arg(ap, int));
            break;
        case 's':
            kputs(va_arg(ap, char*));
            break;
        case 'd':
            if (longarg) {
                kprintuint((uint64)va_arg(ap, sint64), 10, 1);
            } else {
                kprintuint((uint64)(sint64)va_arg(ap, int), 10, 1);
            }
            break;
        case 'u':
            if (longarg) {
                kprintuint(va_arg(ap, uint64), 10, 0);
            } else {
                kprintuint((uint64)va_arg(ap, uint), 10, 0);
            }
            break;
        case 'x':
            if (longarg) {
                kprintuint(va_arg(ap, uint64), 16, 0);
            } else {
                kprintuint((uint64)va_arg(ap, uint), 16, 0);
            }
            break;
        case 'p':
            kputs("0x");
            kprintuint(va_arg(ap, uint64), 16, 0);
            break;
        default:
            kputc('%');
            kputc(*fmt);
            break;
        }
    }
}

void kprintf_init(void) {
    spinlock_init(&kprintf_lock, "kernel printf");
    kprintf_lock_ready = 1;
}

void kprintf_unlocked(char* fmt, ...) {
    va_list ap;

    va_start(ap, fmt);
    vkprintf(fmt, ap);
    va_end(ap);
}

void kprintf(char* fmt, ...) {
    va_list ap;

    if (kprintf_lock_ready) {
        spinlock_acquire(&kprintf_lock);
    }
    va_start(ap, fmt);
    vkprintf(fmt, ap);
    va_end(ap);
    if (kprintf_lock_ready) {
        spinlock_release(&kprintf_lock);
    }
}

void panic(char* msg) {
    kprintf("panic: %s\n", msg);
    kprintf("minios tests failed\n");
    platform_halt(1);
}
