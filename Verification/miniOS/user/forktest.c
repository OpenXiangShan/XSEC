#include "user.h"

int main(void) {
    int status = 0;
    int pid = fork();

    if (pid < 0) {
        fail("forktest", "fork");
    }
    if (pid == 0) {
        exec("/child");
        exit(99);
    }
    if (wait(&status) != pid) {
        fail("forktest", "wait pid");
    }
    if (status != 7) {
        fail("forktest", "child exit status");
    }
    pass("forktest");
    return 0;
}
