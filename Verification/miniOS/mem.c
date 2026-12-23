#include "inc/type.h"
#include "inc/mem.h"

void* memset(void* dst, int c, uint64 n) {
    uchar* p = (uchar*)dst;
    while (n-- > 0) {
        *p++ = (uchar)c;
    }
    return dst;
}

void* memmove(void* dst, const void* src, uint64 n) {
    uchar* d = (uchar*)dst;
    const uchar* s = (const uchar*)src;

    if (s < d && s + n > d) {
        s += n;
        d += n;
        while (n-- > 0) {
            *--d = *--s;
        }
    } else {
        while (n-- > 0) {
            *d++ = *s++;
        }
    }
    return dst;
}

char* safestrcpy(char* dst, const char* src, uint64 n) {
    char* orig = dst;

    if (n == 0) {
        return orig;
    }

    while (--n > 0 && *src != '\0') {
        *dst++ = *src++;
    }
    *dst = '\0';
    return orig;
}
