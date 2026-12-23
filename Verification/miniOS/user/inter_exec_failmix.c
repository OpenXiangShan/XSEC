#include "user.h"

int main(void) {
    char* heap = sbrk(4096);
    char local[512];

    if (heap == (void*)-1) {
        exit(41);
    }
    for (int i = 0; i < 4096; i = i + 1) {
        heap[i] = (char)((i + 9) & 0x7f);
    }
    for (int i = 0; i < (int)sizeof(local); i = i + 1) {
        local[i] = (char)((i + 3) & 0x7f);
    }
    if (exec("/missing_inter_exec") != -1) {
        exit(42);
    }
    for (int i = 0; i < 4096; i = i + 1) {
        if (heap[i] != (char)((i + 9) & 0x7f)) {
            exit(43);
        }
    }
    for (int i = 0; i < (int)sizeof(local); i = i + 1) {
        if (local[i] != (char)((i + 3) & 0x7f)) {
            exit(44);
        }
    }
    exit(83);
    return 0;
}
