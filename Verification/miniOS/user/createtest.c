#include "user.h"

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("createtest", msg);
    }
}

static int has_entry(const char* path, const char* name) {
    struct dirent entries[32];
    int n = getdents(path, entries, 32);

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

static void read_file(const char* path, char* buf, int max) {
    int fd = open(path, O_RDONLY);
    int n;

    expect(fd >= 0, "open read");
    memset(buf, 0, max);
    n = read(fd, buf, max - 1);
    expect(n >= 0, "read file");
    expect(close(fd) == 0, "close read");
}

static void create_write_check(const char* path, const char* msg) {
    char buf[64];
    int fd = open(path, O_CREATE | O_RDWR);

    expect(fd >= 0, "create file");
    expect(write(fd, msg, strlen(msg)) == strlen(msg), "write created");
    expect(close(fd) == 0, "close created");
    read_file(path, buf, sizeof(buf));
    expect(strcmp(buf, msg) == 0, "created contents");
}

static void test_create_nested(void) {
    create_write_check("/fsfiles/nested/deep/newfile", "nested create\n");
    expect(has_entry("/fsfiles/nested/deep", "newfile"), "new entry visible");
    expect(open("/fsfiles/nested/deep/newfile", O_CREATE | O_RDWR) < 0, "duplicate create fails");
    expect(open("/fsfiles/nested/deep/missing/leaf", O_CREATE | O_RDWR) < 0, "missing parent fails");
    expect(open("/", O_CREATE | O_RDWR) < 0, "create root fails");
    expect(open("/fsfiles/nested/deep/.", O_CREATE | O_RDWR) < 0, "create dot fails");
    expect(open("/fsfiles/nested/deep/..", O_CREATE | O_RDWR) < 0, "create dotdot fails");
}

static void test_unlink_open_file(void) {
    char buf[64];
    int fd;

    create_write_check("/fsfiles/nested/deep/tempunlink", "held open\n");
    fd = open("/fsfiles/nested/deep/tempunlink", O_RDWR);
    expect(fd >= 0, "open before unlink");
    expect(unlink("/fsfiles/nested/deep/tempunlink") == 0, "unlink open file");
    expect(!has_entry("/fsfiles/nested/deep", "tempunlink"), "entry removed");
    expect(open("/fsfiles/nested/deep/tempunlink", O_RDONLY) < 0, "open removed fails");
    memset(buf, 0, sizeof(buf));
    expect(read(fd, buf, sizeof(buf) - 1) == 10, "read unlinked open file");
    expect(strcmp(buf, "held open\n") == 0, "unlinked open contents");
    expect(close(fd) == 0, "close unlinked open");

    create_write_check("/fsfiles/nested/deep/tempunlink", "reused inode\n");
    read_file("/fsfiles/nested/deep/tempunlink", buf, sizeof(buf));
    expect(strcmp(buf, "reused inode\n") == 0, "recreate after unlink");
    expect(unlink("/fsfiles/nested/deep/tempunlink") == 0, "unlink recreated");
}

static void test_unlink_edges(void) {
    expect(unlink("/fsfiles/nested/deep") < 0, "unlink dir fails");
    expect(unlink("/") < 0, "unlink root fails");
    expect(unlink("/fsfiles/nested/deep/.") < 0, "unlink dot fails");
    expect(unlink("/fsfiles/nested/deep/..") < 0, "unlink dotdot fails");
    expect(unlink("/fsfiles/nested/deep/no-such") < 0, "unlink missing fails");
}

static void test_create_race(void) {
    const int nchild = 8;
    int winners = 0;

    unlink("/fsfiles/nested/deep/racefile");
    for (int i = 0; i < nchild; i = i + 1) {
        int pid = fork();
        expect(pid >= 0, "fork create race");
        if (pid == 0) {
            int fd = open("/fsfiles/nested/deep/racefile", O_CREATE | O_RDWR);
            if (fd >= 0) {
                char c = '0' + i;
                write(fd, &c, 1);
                close(fd);
                exit(0);
            }
            exit(1);
        }
    }

    for (int i = 0; i < nchild; i = i + 1) {
        int status = -1;
        expect(wait(&status) > 0, "wait create race");
        if (status == 0) {
            winners = winners + 1;
        }
    }
    expect(winners == 1, "one create winner");
    expect(has_entry("/fsfiles/nested/deep", "racefile"), "race entry exists");
    expect(unlink("/fsfiles/nested/deep/racefile") == 0, "unlink race file");
}

static void test_unlink_race(void) {
    const int nchild = 8;
    int winners = 0;

    create_write_check("/fsfiles/nested/deep/raceunlink", "delete me\n");
    for (int i = 0; i < nchild; i = i + 1) {
        int pid = fork();
        expect(pid >= 0, "fork unlink race");
        if (pid == 0) {
            exit(unlink("/fsfiles/nested/deep/raceunlink") == 0 ? 0 : 1);
        }
    }

    for (int i = 0; i < nchild; i = i + 1) {
        int status = -1;
        expect(wait(&status) > 0, "wait unlink race");
        if (status == 0) {
            winners = winners + 1;
        }
    }
    expect(winners == 1, "one unlink winner");
    expect(open("/fsfiles/nested/deep/raceunlink", O_RDONLY) < 0, "race unlinked missing");
}

int main(void) {
    test_create_nested();
    test_unlink_open_file();
    test_unlink_edges();
    test_create_race();
    test_unlink_race();

    pass("createtest");
    return 0;
}
