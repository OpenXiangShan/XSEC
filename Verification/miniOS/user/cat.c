#include "user.h"

static int catfd(int fd, const char* name) {
    char buf[256];
    int n;

    while ((n = read(fd, buf, sizeof(buf))) > 0) {
        int off = 0;
        while (off < n) {
            int w = write(1, buf + off, n - off);
            if (w <= 0) {
                fprintf(2, "cat: write failed\n");
                return -1;
            }
            off = off + w;
        }
    }
    if (n < 0) {
        fprintf(2, "cat: read failed: %s\n", name);
        return -1;
    }
    return 0;
}

int main(int argc, char** argv) {
    int failed = 0;

    if (argc <= 1) {
        exit(catfd(0, "stdin") < 0);
    }

    for (int i = 1; i < argc; i = i + 1) {
        int fd = open(argv[i], O_RDONLY);
        if (fd < 0) {
            fprintf(2, "cat: cannot open %s\n", argv[i]);
            failed = 1;
            continue;
        }
        if (catfd(fd, argv[i]) < 0) {
            failed = 1;
        }
        close(fd);
    }
    exit(failed);
}
