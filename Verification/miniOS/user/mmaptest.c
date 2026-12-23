#include "user.h"

#define PAGE 4096UL
#define MP_PAGES 4
#define MP_CHILDREN 4

static const char pattern[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789  ";

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("mmaptest", msg);
    }
}

static char expected_at(int off) {
    return pattern[off % (int)(sizeof(pattern) - 1)];
}

static void read_file(const char* path, char* buf, int n) {
    int fd = open(path, O_RDONLY);

    expect(fd >= 0, "open read file");
    memset(buf, 0, n + 1);
    expect(read(fd, buf, n) == n, "read file");
    expect(close(fd) == 0, "close read file");
}

static void write_full_file(const char* path, int pages) {
    char page[PAGE];
    int fd = open(path, O_CREATE | O_RDWR);

    expect(fd >= 0, "create full file");
    for (int p = 0; p < pages; p = p + 1) {
        for (int i = 0; i < (int)PAGE; i = i + 1) {
            page[i] = (char)('a' + ((p * 13 + i) % 26));
        }
        expect(write(fd, page, PAGE) == (int)PAGE, "write full page");
    }
    expect(close(fd) == 0, "close full file");
}

static char multipage_expected(int page, int off) {
    return (char)('a' + ((page * 13 + off) % 26));
}

static void verify_multipage_file(const char* path, int pages) {
    char page[PAGE];
    int fd = open(path, O_RDONLY);

    expect(fd >= 0, "verify open");
    for (int p = 0; p < pages; p = p + 1) {
        expect(read(fd, page, PAGE) == (int)PAGE, "verify read page");
        for (int i = 0; i < (int)PAGE; i = i + 509) {
            expect(page[i] == multipage_expected(p, i), "verify page pattern");
        }
    }
    expect(close(fd) == 0, "verify close");
}

static void test_bad_args(void) {
    void* p;
    int fd = open("/fsfiles/block4096.txt", O_RDONLY);

    expect(fd >= 0, "bad args open");
    expect(mmap(0, 0, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) == MAP_FAILED,
           "zero length fails");
    expect(mmap(0, PAGE, PROT_READ, MAP_PRIVATE | MAP_SHARED | MAP_ANONYMOUS, -1, 0) ==
           MAP_FAILED, "shared private fails");
    expect(mmap(0, PAGE, PROT_READ, MAP_PRIVATE, fd, 1) == MAP_FAILED,
           "unaligned offset fails");
    expect(mmap((void*)123, PAGE, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) ==
           MAP_FAILED, "unaligned addr fails");
    p = mmap(0, PAGE, PROT_READ, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    expect(p != MAP_FAILED, "bad args scratch map");
    expect(mmap(p, PAGE, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) == MAP_FAILED,
           "nonfixed overlap fails");
    expect(munmap((char*)p + 1, PAGE) < 0, "unaligned munmap fails");
    expect(munmap(p, PAGE) == 0, "bad args scratch unmap");
    expect(close(fd) == 0, "bad args close");
}

static void test_anonymous_and_fixed(void) {
    char* p = mmap(0, PAGE * 3, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

    expect(p != MAP_FAILED, "anon mmap");
    for (int i = 0; i < (int)(PAGE * 3); i = i + 257) {
        expect(p[i] == 0, "anon zero fill");
        p[i] = (char)(i / 257 + 11);
    }
    expect(munmap(p + PAGE, PAGE) == 0, "middle munmap");
    expect(p[0] == 11, "left after split");
    int right_off = 257 * 32;
    expect(p[right_off] == (char)(right_off / 257 + 11), "right after split");

    char* q = mmap(p + PAGE, PAGE, PROT_READ | PROT_WRITE,
                   MAP_FIXED | MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    expect(q == p + PAGE, "fixed fills hole");
    expect(q[0] == 0, "fixed new page zero");
    q[0] = 99;
    expect(p[0] == 11 && p[right_off] == (char)(right_off / 257 + 11),
           "fixed preserves neighbors");

    expect(munmap(p, PAGE * 3) < 0, "munmap crossing vmas fails");
    expect(munmap(p, PAGE) == 0, "unmap left");
    expect(munmap(q, PAGE) == 0, "unmap middle");
    expect(munmap(p + 2 * PAGE, PAGE) == 0, "unmap right");
}

static void test_private_file(void) {
    int fd = open("/fsfiles/block8192.txt", O_RDONLY);
    char* p;

    expect(fd >= 0, "private open");
    p = mmap(0, PAGE * 2, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
    expect(p != MAP_FAILED, "private mmap");
    expect(close(fd) == 0, "private close before use");
    for (int i = 0; i < (int)(PAGE * 2); i = i + 521) {
        expect(p[i] == expected_at(i), "private file contents");
    }
    p[0] = '!';
    p[PAGE + 7] = '?';
    expect(munmap(p, PAGE * 2) == 0, "private munmap");

    fd = open("/fsfiles/block8192.txt", O_RDONLY);
    expect(fd >= 0, "private reopen");
    char buf[16];
    memset(buf, 0, sizeof(buf));
    expect(read(fd, buf, 8) == 8, "private reread");
    expect(buf[0] == expected_at(0), "private does not write back");
    expect(close(fd) == 0, "private close");
}

static void test_shared_file_and_partial_unmap(void) {
    const char before[] = "mmap-shared-before\n";
    const char after[] = "mmap-shared-after\n";
    char buf[64];
    int fd = open("/mmaptmp", O_CREATE | O_RDWR);
    char* p;

    expect(fd >= 0, "shared create");
    expect(write(fd, before, sizeof(before) - 1) == (int)sizeof(before) - 1,
           "shared seed");
    p = mmap(0, PAGE * 2, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    expect(p != MAP_FAILED, "shared mmap");
    expect(close(fd) == 0, "shared close before munmap");
    expect(p[0] == before[0], "shared initial contents");
    memmove(p, after, sizeof(after) - 1);
    p[PAGE + 3] = 'Z';
    expect(munmap(p + PAGE, PAGE) == 0, "shared tail unmap");
    expect(munmap(p, PAGE) == 0, "shared head unmap");

    read_file("/mmaptmp", buf, sizeof(after) - 1);
    expect(strcmp(buf, after) == 0, "shared write back");

    fd = open("/mmaptmp", O_RDONLY);
    expect(fd >= 0, "shared readonly open");
    p = mmap(0, PAGE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    expect(p == MAP_FAILED, "shared writable needs writable fd");
    expect(close(fd) == 0, "shared readonly close");
}

static void test_multipage_file_rw(void) {
    const char path[] = "/mmapmulti";
    int fd;
    char* p;
    char check[PAGE];

    write_full_file(path, 4);
    verify_multipage_file(path, 4);

    fd = open(path, O_RDWR);
    expect(fd >= 0, "multipage open");
    p = mmap(0, PAGE * 4, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    expect(p != MAP_FAILED, "multipage mmap");
    expect(close(fd) == 0, "multipage close fd");

    expect(p[0] == multipage_expected(0, 0), "multipage first byte");
    expect(p[PAGE - 1] == multipage_expected(0, PAGE - 1), "multipage page0 end");
    expect(p[PAGE] == multipage_expected(1, 0), "multipage page1 start");
    expect(p[2 * PAGE + 123] == multipage_expected(2, 123), "multipage page2 data");
    expect(p[3 * PAGE + PAGE - 2] == multipage_expected(3, PAGE - 2),
           "multipage page3 end");

    p[0] = 'A';
    p[PAGE - 1] = 'B';
    p[PAGE] = 'C';
    p[2 * PAGE + 123] = 'D';
    p[3 * PAGE + PAGE - 2] = 'E';
    expect(munmap(p, PAGE * 4) == 0, "multipage munmap");

    fd = open(path, O_RDONLY);
    expect(fd >= 0, "multipage reopen");
    expect(read(fd, check, PAGE) == (int)PAGE, "multipage reread page0");
    expect(check[0] == 'A', "multipage persisted first");
    expect(check[PAGE - 1] == 'B', "multipage persisted boundary left");
    expect(read(fd, check, PAGE) == (int)PAGE, "multipage reread page1");
    expect(check[0] == 'C', "multipage persisted boundary right");
    expect(read(fd, check, PAGE) == (int)PAGE, "multipage reread page2");
    expect(check[123] == 'D', "multipage persisted middle");
    expect(read(fd, check, PAGE) == (int)PAGE, "multipage reread page3");
    expect(check[PAGE - 2] == 'E', "multipage persisted tail");
    expect(close(fd) == 0, "multipage close");
}

static void test_fork_private_and_shared(void) {
    char* priv = mmap(0, PAGE, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    int fd = open("/mmapfork", O_CREATE | O_RDWR);
    char seed[] = "fork-shared-parent\n";
    char* shared;
    int pid;
    int status = 0;
    char buf[64];

    expect(priv != MAP_FAILED, "fork private map");
    priv[0] = 'P';
    expect(fd >= 0, "fork shared create");
    expect(write(fd, seed, sizeof(seed) - 1) == (int)sizeof(seed) - 1,
           "fork shared seed");
    shared = mmap(0, PAGE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    expect(shared != MAP_FAILED, "fork shared map");
    expect(close(fd) == 0, "fork close fd");

    pid = fork();
    expect(pid >= 0, "fork");
    if (pid == 0) {
        priv[0] = 'C';
        memmove(shared, "fork-shared-child\n", 18);
        expect(munmap(shared, PAGE) == 0, "child shared munmap");
        expect(munmap(priv, PAGE) == 0, "child private munmap");
        exit(0);
    }

    expect(wait(&status) == pid, "wait fork child");
    expect(status == 0, "child status");
    expect(priv[0] == 'P', "private fork isolation");
    expect(munmap(priv, PAGE) == 0, "parent private munmap");
    expect(munmap(shared, PAGE) == 0, "parent shared munmap");
    read_file("/mmapfork", buf, 18);
    expect(strcmp(buf, "fork-shared-child\n") == 0, "child shared writeback");
}

static void child_disjoint_writer(const char* path, int child) {
    int fd = open(path, O_RDWR);
    char* p;
    int base = child * (int)PAGE;

    expect(fd >= 0, "mp child open");
    p = mmap(0, PAGE * MP_PAGES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    expect(p != MAP_FAILED, "mp child mmap");
    expect(close(fd) == 0, "mp child close fd");

    for (int i = 0; i < (int)PAGE; i = i + 1) {
        p[base + i] = (char)('0' + child);
    }
    p[base] = (char)('A' + child);
    p[base + PAGE - 1] = (char)('a' + child);
    expect(munmap(p, PAGE * MP_PAGES) == 0, "mp child munmap");
    exit(0);
}

static void test_multiprocess_safe_shared_file(void) {
    const char path[] = "/mmapmp";
    int pids[MP_CHILDREN];
    int status;
    char page[PAGE];
    int fd;

    write_full_file(path, MP_PAGES);

    for (int c = 0; c < MP_CHILDREN; c = c + 1) {
        int pid = fork();
        expect(pid >= 0, "mp fork");
        if (pid == 0) {
            child_disjoint_writer(path, c);
        }
        pids[c] = pid;
    }

    for (int c = 0; c < MP_CHILDREN; c = c + 1) {
        int got = wait(&status);
        expect(got >= 0, "mp wait");
        expect(status == 0, "mp child status");
        int seen = 0;
        for (int i = 0; i < MP_CHILDREN; i = i + 1) {
            if (pids[i] == got) {
                seen = 1;
            }
        }
        expect(seen, "mp known child");
    }

    fd = open(path, O_RDONLY);
    expect(fd >= 0, "mp verify open");
    for (int c = 0; c < MP_CHILDREN; c = c + 1) {
        expect(read(fd, page, PAGE) == (int)PAGE, "mp verify read");
        expect(page[0] == (char)('A' + c), "mp page start");
        expect(page[1] == (char)('0' + c), "mp page body");
        expect(page[PAGE / 2] == (char)('0' + c), "mp page middle");
        expect(page[PAGE - 1] == (char)('a' + c), "mp page end");
    }
    expect(close(fd) == 0, "mp verify close");
}

int main(void) {
    test_bad_args();
    test_anonymous_and_fixed();
    test_private_file();
    test_shared_file_and_partial_unmap();
    test_multipage_file_rw();
    test_fork_private_and_shared();
    test_multiprocess_safe_shared_file();
    pass("mmaptest");
    return 0;
}
