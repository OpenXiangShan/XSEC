#include "user.h"

int main(void) {
    char buf[64];
    char file[32];
    int fd;

    if (getcwd(buf, sizeof(buf)) < 0) {
        fail("cwd_exec_check", "getcwd");
    }
    if (strcmp(buf, "/fsfiles/nested") != 0) {
        fail("cwd_exec_check", "cwd inherited across exec");
    }

    fd = open("deep/leaf.txt", O_RDONLY);
    if (fd < 0) {
        fail("cwd_exec_check", "relative open");
    }
    memset(file, 0, sizeof(file));
    if (read(fd, file, 22) != 22) {
        fail("cwd_exec_check", "relative read");
    }
    if (close(fd) < 0) {
        fail("cwd_exec_check", "close");
    }
    if (strcmp(file, "nested leaf from mkfs\n") != 0) {
        fail("cwd_exec_check", "relative contents");
    }

    exit(0);
}
