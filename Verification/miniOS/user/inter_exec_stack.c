#include "user.h"

static void deep(int depth) {
    char buf[1000];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((depth + i) & 0x7f);
    }
    if (depth > 0) {
        deep(depth - 1);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((depth + i) & 0x7f)) {
            exit(35);
        }
    }
}

int main(void) {
    char* p = sbrk(12288);

    if (p == (void*)-1) {
        exit(36);
    }
    for (int i = 0; i < 12288; i = i + 1) {
        p[i] = (char)((i * 11) & 0x7f);
    }
    deep(20);
    exit(82);
    return 0;
}
