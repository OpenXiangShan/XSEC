#include "user.h"

#define CHILDREN 12
#define HEAP_PAGES 6
#define PAGE 4096

static void fill_pattern(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (char)((i * 31 + seed) & 0x7f);
    }
}

static void check_pattern(const char* p, int n, int seed, const char* where) {
    for (int i = 0; i < n; i = i + 1) {
        if (p[i] != (char)((i * 31 + seed) & 0x7f)) {
            fail("vmstress", where);
        }
    }
}

static void stack_burn(int depth, int seed) {
    char buf[1500];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth + i) & 0x7f);
    }
    if (depth > 0) {
        stack_burn(depth - 1, seed + 3);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth + i) & 0x7f)) {
            fail("vmstress", "stack corruption");
        }
    }
}

static void heap_pages(int id) {
    char* base = sbrk(0);
    if (base == (void*)-1) {
        fail("vmstress", "initial sbrk");
    }

    char* heap = sbrk(HEAP_PAGES * PAGE);
    if (heap != base) {
        fail("vmstress", "sbrk return");
    }
    for (int p = 0; p < HEAP_PAGES; p = p + 1) {
        char* page = heap + p * PAGE;
        fill_pattern(page, PAGE, id * 17 + p);
    }
    for (int p = 0; p < HEAP_PAGES; p = p + 1) {
        char* page = heap + p * PAGE;
        check_pattern(page, PAGE, id * 17 + p, "heap page contents");
    }

    char* brk = sbrk(0);
    if (brk != base + HEAP_PAGES * PAGE) {
        fail("vmstress", "sbrk high water");
    }
    if (sbrk(-2 * PAGE) != brk) {
        fail("vmstress", "sbrk shrink");
    }
    if (sbrk(0) != base + (HEAP_PAGES - 2) * PAGE) {
        fail("vmstress", "sbrk after shrink");
    }
    if (sbrk(-HEAP_PAGES * PAGE) != (void*)-1) {
        fail("vmstress", "sbrk below heap");
    }
}

static void allocator_churn(int id) {
    void* ptrs[20];
    int sizes[20];

    for (int round = 0; round < 5; round = round + 1) {
        for (int i = 0; i < 20; i = i + 1) {
            sizes[i] = ((i + 1) * 97 + id * 53 + round * 29) % 3000 + 1;
            ptrs[i] = malloc((unsigned long)sizes[i]);
            if (ptrs[i] == 0) {
                fail("vmstress", "malloc churn");
            }
            fill_pattern((char*)ptrs[i], sizes[i], id + round + i);
        }

        for (int i = 0; i < 20; i = i + 2) {
            check_pattern((char*)ptrs[i], sizes[i], id + round + i, "malloc contents");
            free(ptrs[i]);
            ptrs[i] = 0;
        }

        for (int i = 1; i < 20; i = i + 2) {
            check_pattern((char*)ptrs[i], sizes[i], id + round + i, "live malloc contents");
            int old = sizes[i];
            sizes[i] = sizes[i] + 513;
            ptrs[i] = realloc(ptrs[i], (unsigned long)sizes[i]);
            if (ptrs[i] == 0) {
                fail("vmstress", "realloc churn");
            }
            check_pattern((char*)ptrs[i], old, id + round + i, "realloc preserved");
            fill_pattern((char*)ptrs[i], sizes[i], id + round + i + 9);
        }

        for (int i = 1; i < 20; i = i + 2) {
            check_pattern((char*)ptrs[i], sizes[i], id + round + i + 9, "realloc contents");
            free(ptrs[i]);
        }
    }

    char* z = calloc(257, 13);
    if (z == 0) {
        fail("vmstress", "calloc alloc");
    }
    for (int i = 0; i < 257 * 13; i = i + 1) {
        if (z[i] != 0) {
            fail("vmstress", "calloc zero");
        }
    }
    free(z);
}

static void child_work(int id) {
    heap_pages(id);
    allocator_churn(id);
    stack_burn(18, id * 11);
    exit(20 + id);
}

static void fork_isolation(void) {
    char* p = sbrk(PAGE);
    int status = 0;
    int pid;

    if (p == (void*)-1) {
        fail("vmstress", "isolation sbrk");
    }
    fill_pattern(p, PAGE, 77);

    pid = fork();
    if (pid < 0) {
        fail("vmstress", "isolation fork");
    }
    if (pid == 0) {
        check_pattern(p, PAGE, 77, "child inherited heap");
        fill_pattern(p, PAGE, 88);
        stack_burn(12, 44);
        exit(33);
    }
    if (wait(&status) != pid || status != 33) {
        fail("vmstress", "isolation wait");
    }
    check_pattern(p, PAGE, 77, "parent heap isolation");
}

static void expect_killed(int mode) {
    int pid;
    int status = 0;

    pid = fork();
    if (pid < 0) {
        fail("vmstress", "bad access fork");
    }
    if (pid == 0) {
        if (mode == 0) {
            char* p = sbrk(PAGE);
            if (p == (void*)-1) {
                exit(2);
            }
            if (sbrk(-PAGE) == (void*)-1) {
                exit(3);
            }
            p[0] = 1;
        } else {
            volatile char* p = (volatile char*)sbrk(0);
            p[0] = 1;
        }
        exit(4);
    }
    if (wait(&status) != pid) {
        fail("vmstress", "bad access wait");
    }
    if (status != -1) {
        fail("vmstress", "bad access survived");
    }
}

int main(void) {
    int pids[CHILDREN];
    int status = 0;
    int seen[CHILDREN];

    puts("vmstress: spawning workers\n");
    for (int i = 0; i < CHILDREN; i = i + 1) {
        seen[i] = 0;
        pids[i] = fork();
        if (pids[i] < 0) {
            fail("vmstress", "worker fork");
        }
        if (pids[i] == 0) {
            child_work(i);
        }
    }

    for (int done = 0; done < CHILDREN; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        if (pid < 0) {
            fail("vmstress", "worker wait");
        }
        for (int i = 0; i < CHILDREN; i = i + 1) {
            if (pid == pids[i]) {
                matched = 1;
                if (seen[i] != 0 || status != 20 + i) {
                    fail("vmstress", "worker status");
                }
                seen[i] = 1;
            }
        }
        if (!matched) {
            fail("vmstress", "unknown child");
        }
    }

    fork_isolation();
    expect_killed(0);
    expect_killed(1);
    pass("vmstress");
    return 0;
}
