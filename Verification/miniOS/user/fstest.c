#include "user.h"

struct testcase {
    const char* path;
    int size;
};

static const char pattern[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789  ";

static struct testcase cases[] = {
    {"/fsfiles/small16.txt", 16},
    {"/fsfiles/block512.txt", 512},
    {"/fsfiles/block1024.txt", 1024},
    {"/fsfiles/block4096.txt", 4096},
    {"/fsfiles/block8192.txt", 8192},
};

static char expected_at(int off) {
    return pattern[off % (sizeof(pattern) - 1)];
}

static void check_generated_file(const char* path, int size) {
    char buf[257];
    int fd = open(path, O_RDONLY);
    int total = 0;

    if (fd < 0) {
        fail("fstest", "open generated file");
    }

    while (total < size) {
        int want = sizeof(buf);
        if (want > size - total) {
            want = size - total;
        }
        int n = read(fd, buf, want);
        if (n <= 0) {
            fail("fstest", "short generated file read");
        }
        for (int i = 0; i < n; i = i + 1) {
            if (buf[i] != expected_at(total + i)) {
                fail("fstest", "generated file contents");
            }
        }
        total = total + n;
    }

    if (read(fd, buf, 1) != 0) {
        fail("fstest", "generated file eof");
    }
    if (close(fd) < 0) {
        fail("fstest", "close generated file");
    }
}

int main(void) {
    char buf[64];
    int fd;
    int n;

    memset(buf, 0, sizeof(buf));
    fd = open("/README", O_RDONLY);
    if (fd < 0) {
        fail("fstest", "open README");
    }
    n = read(fd, buf, sizeof(buf) - 1);
    if (n != 32) {
        fail("fstest", "read README size");
    }
    if (strcmp(buf, "MiniOS initial filesystem image\n") != 0) {
        fail("fstest", "README contents");
    }
    if (close(fd) < 0) {
        fail("fstest", "close README");
    }

    for (int i = 0; i < (int)(sizeof(cases) / sizeof(cases[0])); i = i + 1) {
        check_generated_file(cases[i].path, cases[i].size);
    }

    fd = open("/missing", O_RDONLY);
    if (fd >= 0) {
        fail("fstest", "open missing file succeeded");
    }
    pass("fstest");
    return 0;
}
