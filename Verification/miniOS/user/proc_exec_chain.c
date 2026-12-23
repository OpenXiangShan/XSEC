#include "user.h"

int main(void) {
    char* p = malloc(2048);

    if (p == 0) {
        exit(52);
    }
    for (int i = 0; i < 2048; i = i + 1) {
        p[i] = (char)((i * 7) & 0x7f);
    }
    exec("/proc_exec_ok");
    exit(53);
    return 0;
}
