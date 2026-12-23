#include "user.h"

static void stack_use(int depth, int seed) {
    char buf[1200];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth + i * 3) & 0x7f);
    }
    if (depth > 0) {
        stack_use(depth - 1, seed + 7);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth + i * 3) & 0x7f)) {
            exit(31);
        }
    }
}

int main(void) {
    void* blocks[10];

    for (int i = 0; i < 10; i = i + 1) {
        int n = 700 + i * 211;
        blocks[i] = malloc((unsigned long)n);
        if (blocks[i] == 0) {
            exit(32);
        }
        for (int j = 0; j < n; j = j + 1) {
            ((char*)blocks[i])[j] = (char)((i + j) & 0x7f);
        }
    }
    for (int i = 0; i < 10; i = i + 2) {
        free(blocks[i]);
    }
    stack_use(14, 5);
    exit(81);
    return 0;
}
