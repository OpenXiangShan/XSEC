#include "user.h"

static void check_pattern(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        if (p[i] != (char)((i + seed) & 0x7f)) {
            fail("memtest", "bad pattern");
        }
    }
}

static void fill_pattern(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (char)((i + seed) & 0x7f);
    }
}

static void stack_touch(int depth) {
    char buf[1024];
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)(depth + i);
    }
    if (depth > 0) {
        stack_touch(depth - 1);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)(depth + i)) {
            fail("memtest", "stack contents");
        }
    }
}

int main(void) {
    char* brk0 = sbrk(0);
    if (brk0 == (void*)-1) {
        fail("memtest", "sbrk get break");
    }

    char* p = sbrk(8192);
    if (p != brk0) {
        fail("memtest", "sbrk grow return");
    }
    fill_pattern(p, 8192, 3);
    check_pattern(p, 8192, 3);

    char* brk1 = sbrk(0);
    if (brk1 != brk0 + 8192) {
        fail("memtest", "sbrk grow size");
    }
    if (sbrk(-4096) != brk1) {
        fail("memtest", "sbrk shrink return");
    }
    if (sbrk(0) != brk0 + 4096) {
        fail("memtest", "sbrk shrink size");
    }
    if (sbrk(-8192) != (void*)-1) {
        fail("memtest", "sbrk underflow");
    }

    char* a = malloc(100);
    char* b = malloc(5000);
    if (a == 0 || b == 0) {
        fail("memtest", "malloc");
    }
    fill_pattern(a, 100, 11);
    fill_pattern(b, 5000, 17);
    check_pattern(a, 100, 11);
    check_pattern(b, 5000, 17);

    char* c = calloc(64, 8);
    if (c == 0) {
        fail("memtest", "calloc");
    }
    for (int i = 0; i < 512; i = i + 1) {
        if (c[i] != 0) {
            fail("memtest", "calloc zero");
        }
    }

    a = realloc(a, 300);
    if (a == 0) {
        fail("memtest", "realloc grow");
    }
    check_pattern(a, 100, 11);
    fill_pattern(a, 300, 23);
    a = realloc(a, 50);
    if (a == 0) {
        fail("memtest", "realloc shrink");
    }
    check_pattern(a, 50, 23);

    free(a);
    free(b);
    free(c);
    char* d = malloc(80);
    if (d == 0) {
        fail("memtest", "malloc after free");
    }
    free(d);

    stack_touch(8);
    pass("memtest");
    return 0;
}
