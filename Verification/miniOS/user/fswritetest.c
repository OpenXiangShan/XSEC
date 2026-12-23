#include "user.h"

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("fswritetest", msg);
    }
}

static void read_exact(const char* path, char* buf, int n) {
    int fd = open(path, O_RDONLY);
    expect(fd >= 0, "open read");
    memset(buf, 0, n + 1);
    expect(read(fd, buf, n) == n, "read exact");
    expect(close(fd) == 0, "close read");
}

static int has_entry(const char* path, const char* name) {
    struct dirent entries[16];
    int n = getdents(path, entries, 16);

    if (n < 0) {
        return 0;
    }
    for (int i = 0; i < n; i = i + 1) {
        char entry[MINIOS_DIRSIZ + 1];
        memset(entry, 0, sizeof(entry));
        memmove(entry, entries[i].name, MINIOS_DIRSIZ);
        if (strcmp(entry, name) == 0) {
            return 1;
        }
    }
    return 0;
}

int main(void) {
    char buf[64];
    const char msg[] = "updated through fs write\n";

    read_exact("/fsfiles/nested/deep/leaf.txt", buf, 22);
    expect(strcmp(buf, "nested leaf from mkfs\n") == 0, "absolute nested read");

    expect(chdir("/fsfiles/nested") == 0, "chdir nested");
    expect(getcwd(buf, sizeof(buf)) == 0, "getcwd nested");
    expect(strcmp(buf, "/fsfiles/nested") == 0, "cwd contents");
    expect(has_entry(".", "deep"), "getdents relative");

    read_exact("deep/leaf.txt", buf, 22);
    expect(strcmp(buf, "nested leaf from mkfs\n") == 0, "relative nested read");

    int fd = open("write.txt", O_RDWR);
    expect(fd >= 0, "open write");
    expect(write(fd, msg, sizeof(msg) - 1) == (int)sizeof(msg) - 1, "write file");
    expect(close(fd) == 0, "close write");

    read_exact("/fsfiles/nested/write.txt", buf, sizeof(msg) - 1);
    expect(strcmp(buf, msg) == 0, "written contents");

    expect(chdir("deep/..") == 0, "chdir dotdot");
    expect(getcwd(buf, sizeof(buf)) == 0, "getcwd dotdot");
    expect(strcmp(buf, "/fsfiles/nested") == 0, "cwd after dotdot");

    pass("fswritetest");
    return 0;
}
