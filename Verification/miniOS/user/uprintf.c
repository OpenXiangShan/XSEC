#include "user.h"

typedef __builtin_va_list va_list;

#define va_start(ap, last) __builtin_va_start(ap, last)
#define va_arg(ap, type)   __builtin_va_arg(ap, type)
#define va_end(ap)         __builtin_va_end(ap)

struct outbuf {
    char* buf;
    unsigned long cap;
    unsigned long len;
    int fd;
    int to_fd;
};

static void outch(struct outbuf* out, int ch) {
    if (out->to_fd) {
        char c = (char)ch;
        write(out->fd, &c, 1);
    } else if (out->cap != 0 && out->len + 1 < out->cap) {
        out->buf[out->len] = (char)ch;
    }
    out->len = out->len + 1;
}

static void outs(struct outbuf* out, const char* s) {
    if (s == 0) {
        s = "(null)";
    }
    while (*s != '\0') {
        outch(out, *s);
        s++;
    }
}

static void out_uint(struct outbuf* out, unsigned long x, unsigned int base) {
    char digits[] = "0123456789abcdef";
    char buf[32];
    int i = 0;

    if (x == 0) {
        outch(out, '0');
        return;
    }
    while (x != 0) {
        buf[i] = digits[x % base];
        i++;
        x = x / base;
    }
    while (i > 0) {
        i--;
        outch(out, buf[i]);
    }
}

static void out_int(struct outbuf* out, long x) {
    if (x < 0) {
        outch(out, '-');
        out_uint(out, (unsigned long)(-x), 10);
    } else {
        out_uint(out, (unsigned long)x, 10);
    }
}

static void out_uint_padded(struct outbuf* out, unsigned long x, int width) {
    char buf[20];
    int i;

    for (i = width - 1; i >= 0; i--) {
        buf[i] = (char)('0' + (x % 10));
        x = x / 10;
    }
    for (i = 0; i < width; i++) {
        outch(out, buf[i]);
    }
}

static void out_double(struct outbuf* out, double x, int precision) {
    union {
        double d;
        unsigned long u;
    } bits;
    unsigned long exp;
    unsigned long frac_bits;
    unsigned long scale = 1;
    unsigned long whole;
    unsigned long frac;
    int i;

    if (precision < 0) {
        precision = 6;
    }
    if (precision > 9) {
        precision = 9;
    }

    bits.d = x;
    exp = (bits.u >> 52) & 0x7ffUL;
    frac_bits = bits.u & ((1UL << 52) - 1);
    if (exp == 0x7ffUL) {
        if (frac_bits != 0) {
            outs(out, "nan");
        } else {
            if ((bits.u >> 63) != 0) {
                outch(out, '-');
            }
            outs(out, "inf");
        }
        return;
    }

    if ((bits.u >> 63) != 0) {
        outch(out, '-');
        x = -x;
    }

    for (i = 0; i < precision; i++) {
        scale = scale * 10;
    }

    if (x >= 18446744073709551616.0) {
        outs(out, "ovf");
        return;
    }

    whole = (unsigned long)x;
    if (precision == 0) {
        if (x - (double)whole >= 0.5) {
            whole++;
        }
        out_uint(out, whole, 10);
        return;
    }

    frac = (unsigned long)((x - (double)whole) * (double)scale + 0.5);
    if (frac >= scale) {
        whole++;
        frac = frac - scale;
    }

    out_uint(out, whole, 10);
    outch(out, '.');
    out_uint_padded(out, frac, precision);
}

static int vformat(struct outbuf* out, const char* fmt, va_list ap) {
    for (; *fmt != '\0'; fmt++) {
        int precision = -1;

        if (*fmt != '%') {
            outch(out, *fmt);
            continue;
        }

        fmt++;
        if (*fmt == '\0') {
            break;
        }

        if (*fmt == '.') {
            precision = 0;
            fmt++;
            while (*fmt >= '0' && *fmt <= '9') {
                precision = precision * 10 + (*fmt - '0');
                fmt++;
            }
            if (*fmt == '\0') {
                break;
            }
        }

        switch (*fmt) {
        case 'c':
            outch(out, va_arg(ap, int));
            break;
        case 's':
            outs(out, va_arg(ap, char*));
            break;
        case 'd':
            out_int(out, va_arg(ap, int));
            break;
        case 'u':
            out_uint(out, va_arg(ap, unsigned int), 10);
            break;
        case 'x':
            out_uint(out, va_arg(ap, unsigned int), 16);
            break;
        case 'p':
            outs(out, "0x");
            out_uint(out, va_arg(ap, unsigned long), 16);
            break;
        case 'f':
            out_double(out, va_arg(ap, double), precision);
            break;
        case '%':
            outch(out, '%');
            break;
        default:
            outch(out, '%');
            if (precision >= 0) {
                outch(out, '.');
            }
            outch(out, *fmt);
            break;
        }
    }

    if (!out->to_fd && out->cap != 0) {
        if (out->len < out->cap) {
            out->buf[out->len] = '\0';
        } else {
            out->buf[out->cap - 1] = '\0';
        }
    }
    return (int)out->len;
}

int vsnprintf(char* buf, unsigned long size, const char* fmt, va_list ap) {
    struct outbuf out;

    out.buf = buf;
    out.cap = size;
    out.len = 0;
    out.fd = -1;
    out.to_fd = 0;
    return vformat(&out, fmt, ap);
}

int snprintf(char* buf, unsigned long size, const char* fmt, ...) {
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vsnprintf(buf, size, fmt, ap);
    va_end(ap);
    return n;
}

int sprintf(char* buf, const char* fmt, ...) {
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vsnprintf(buf, ~0UL, fmt, ap);
    va_end(ap);
    return n;
}

int vfprintf(int fd, const char* fmt, va_list ap) {
    char buf[512];
    int n;

    n = vsnprintf(buf, sizeof(buf), fmt, ap);
    if (n > 0) {
        int to_write = n;
        if (to_write >= (int)sizeof(buf)) {
            to_write = (int)sizeof(buf) - 1;
        }
        write(fd, buf, to_write);
    }
    return n;
}

int fprintf(int fd, const char* fmt, ...) {
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vfprintf(fd, fmt, ap);
    va_end(ap);
    return n;
}

int printf(const char* fmt, ...) {
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vfprintf(1, fmt, ap);
    va_end(ap);
    return n;
}

void puts(const char* s) {
    write(1, s, strlen(s));
}

void putint(int n) {
    printf("%d", n);
}

void fail(const char* test, const char* msg) {
    printf("%s: FAIL: %s\n", test, msg);
    exit(1);
}

void pass(const char* test) {
    printf("%s: PASS\n", test);
    exit(0);
}
