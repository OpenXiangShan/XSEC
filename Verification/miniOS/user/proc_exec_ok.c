#include "user.h"

static void stack_use(int depth, int seed) {
    char buf[900];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth + i) & 0x7f);
    }
    if (depth > 0) {
        stack_use(depth - 1, seed + 5);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth + i) & 0x7f)) {
            exit(41);
        }
    }
}

int main(void) {
    char* p = sbrk(8192);

    if (p == (void*)-1) {
        exit(42);
    }
    for (int i = 0; i < 8192; i = i + 1) {
        p[i] = (char)((i + 19) & 0x7f);
    }
    for (int i = 0; i < 8192; i = i + 1) {
        if (p[i] != (char)((i + 19) & 0x7f)) {
            exit(43);
        }
    }

    stack_use(10, 3);
    exit(77);
    return 0;
}
