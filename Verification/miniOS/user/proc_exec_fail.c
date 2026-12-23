#include "user.h"

int main(void) {
    char marker[32];

    for (int i = 0; i < (int)sizeof(marker); i = i + 1) {
        marker[i] = (char)(i + 1);
    }
    if (exec("/no_such_program") != -1) {
        exit(61);
    }
    for (int i = 0; i < (int)sizeof(marker); i = i + 1) {
        if (marker[i] != (char)(i + 1)) {
            exit(62);
        }
    }
    if (sbrk(4096) == (void*)-1) {
        exit(63);
    }
    exit(66);
    return 0;
}
