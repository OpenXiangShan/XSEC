#include "user.h"

int main(void) {
    char buf[8];
    int fd;
    int fd2;

    fd = open("/hello.txt", O_RDONLY);
    if (fd < 0) {
        fail("fdtest", "open hello.txt");
    }
    fd2 = dup(fd);
    if (fd2 < 0) {
        fail("fdtest", "dup");
    }
    memset(buf, 0, sizeof(buf));
    if (read(fd2, buf, 5) != 5) {
        fail("fdtest", "read duplicate fd");
    }
    if (strcmp(buf, "hello") != 0) {
        fail("fdtest", "duplicate fd contents");
    }
    if (close(fd) < 0 || close(fd2) < 0) {
        fail("fdtest", "close");
    }
    pass("fdtest");
    return 0;
}
