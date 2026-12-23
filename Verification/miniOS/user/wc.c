#include "user.h"

static int wcfd(int fd, const char* name, int print_name) {
    char buf[256];
    int n;
    unsigned long chars = 0;

    while ((n = read(fd, buf, sizeof(buf))) > 0) {
        chars = chars + (unsigned long)n;
    }
    if (n < 0) {
        fprintf(2, "wc: read failed: %s\n", name);
        return -1;
    }

    if (print_name) {
        printf("%u %s\n", (unsigned int)chars, name);
    } else {
        printf("%u\n", (unsigned int)chars);
    }
    return 0;
}

int main(int argc, char** argv) {
    int failed = 0;

    if (argc <= 1) {
        exit(wcfd(0, "stdin", 0) < 0);
    }

    for (int i = 1; i < argc; i = i + 1) {
        int fd = open(argv[i], O_RDONLY);
        if (fd < 0) {
            fprintf(2, "wc: cannot open %s\n", argv[i]);
            failed = 1;
            continue;
        }
        if (wcfd(fd, argv[i], argc > 2) < 0) {
            failed = 1;
        }
        close(fd);
    }
    exit(failed);
}
