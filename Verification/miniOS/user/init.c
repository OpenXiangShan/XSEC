#include "user.h"

// #define INIT_USER_TEST

int main(void) {
    int shellpid = -1;
    #ifdef INIT_USER_TEST
    int testpid = fork();

    if (testpid < 0) {
        fprintf(2, "init: fork runall failed\n");
    } else if (testpid == 0) {
        char* argv[] = {"runall", 0};
        execv("/runall", argv);
        fprintf(2, "init: exec /runall failed\n");
        exit(1);
    } else {
        int status = 0;
        int pid = wait(&status);
        if (pid == testpid && status == 0) {
            printf("init: all tests passed\n");
        } else {
            fprintf(2, "init: all tests failed\n");
        }
    }
    #endif

    for (;;) {
        if (shellpid < 0) {
            shellpid = fork();
            if (shellpid < 0) {
                fprintf(2, "init: fork shell failed\n");
                continue;
            }
            if (shellpid == 0) {
                char* argv[] = {"sh", 0};
                execv("/sh", argv);
                fprintf(2, "init: exec /sh failed\n");
                exit(1);
            }
        }

        int status = 0;
        int pid = wait(&status);
        if (pid < 0) {
            shellpid = -1;
            continue;
        }
        if (pid == shellpid) {
            shellpid = -1;
        }
    }
}
