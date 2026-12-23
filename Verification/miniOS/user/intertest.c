#include "user.h"

#define PAGE 4096
#define WORKERS 18
#define ROUNDS 3

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("intertest", msg);
    }
}

static int pat(int seed, int i) {
    return (seed * 17 + i * 23 + (i >> 3)) & 0x7f;
}

static void fill(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (char)pat(seed, i);
    }
}

static void check(char* p, int n, int seed, const char* msg) {
    for (int i = 0; i < n; i = i + 1) {
        if (p[i] != (char)pat(seed, i)) {
            fail("intertest", msg);
        }
    }
}

static void stack_deep(int depth, int seed) {
    char buf[1300];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth * 19 + i) & 0x7f);
    }
    if (depth > 0) {
        stack_deep(depth - 1, seed + 5);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth * 19 + i) & 0x7f)) {
            fail("intertest", "stack pattern");
        }
    }
}

static void alloc_cycle(int seed, int loops) {
    void* blocks[18];
    int sizes[18];

    for (int r = 0; r < loops; r = r + 1) {
        for (int i = 0; i < 18; i = i + 1) {
            sizes[i] = 64 + ((seed + r * 97 + i * 271) % 4096);
            blocks[i] = malloc((unsigned long)sizes[i]);
            expect(blocks[i] != 0, "alloc block");
            fill((char*)blocks[i], sizes[i], seed + r + i);
        }
        for (int i = 0; i < 18; i = i + 3) {
            check((char*)blocks[i], sizes[i], seed + r + i, "alloc before free");
            free(blocks[i]);
            blocks[i] = 0;
        }
        for (int i = 1; i < 18; i = i + 3) {
            int old = sizes[i];
            check((char*)blocks[i], old, seed + r + i, "realloc source");
            sizes[i] = old + 500 + (i * 13);
            blocks[i] = realloc(blocks[i], (unsigned long)sizes[i]);
            expect(blocks[i] != 0, "realloc block");
            check((char*)blocks[i], old, seed + r + i, "realloc keep");
            fill((char*)blocks[i], sizes[i], seed + r + i + 29);
        }
        for (int i = 0; i < 18; i = i + 1) {
            if (blocks[i] != 0) {
                if (i % 3 == 1) {
                    check((char*)blocks[i], sizes[i], seed + r + i + 29, "realloc final");
                } else {
                    check((char*)blocks[i], sizes[i], seed + r + i, "alloc final");
                }
                free(blocks[i]);
            }
        }
    }
}

static int wait_into_heap(int pid, int expected) {
    int* status = (int*)malloc(sizeof(int));
    int got;

    expect(status != 0, "status heap alloc");
    *status = -999;
    got = wait(status);
    if (got != pid || *status != expected) {
        fail("intertest", "wait heap status");
    }
    free(status);
    return got;
}

static void wait_into_stack(int pid, int expected) {
    int status = -777;

    if (wait(&status) != pid || status != expected) {
        fail("intertest", "wait stack status");
    }
}

static void fork_after_heap_mutation(void) {
    char* base = sbrk(8 * PAGE);
    int status = 0;

    puts("intertest: fork after heap mutation\n");
    expect(base != (void*)-1, "parent heap grow");
    for (int p = 0; p < 8; p = p + 1) {
        fill(base + p * PAGE, PAGE, 100 + p);
    }

    for (int round = 0; round < ROUNDS; round = round + 1) {
        int pid = fork();
        expect(pid >= 0, "heap mutation fork");
        if (pid == 0) {
            for (int p = 0; p < 8; p = p + 1) {
                check(base + p * PAGE, PAGE, 100 + p, "child inherited heap");
            }
            fill(base + (round % 8) * PAGE, PAGE, 200 + round);
            alloc_cycle(300 + round, 2);
            stack_deep(16, round);
            exit(30 + round);
        }
        wait_into_heap(pid, 30 + round);
        for (int p = 0; p < 8; p = p + 1) {
            check(base + p * PAGE, PAGE, 100 + p, "parent heap unchanged");
        }
    }

    int pid = fork();
    expect(pid >= 0, "shrink child fork");
    if (pid == 0) {
        char* p = sbrk(2 * PAGE);
        if (p == (void*)-1) {
            exit(61);
        }
        fill(p, 2 * PAGE, 61);
        if (sbrk(-2 * PAGE) == (void*)-1) {
            exit(62);
        }
        ((volatile char*)sbrk(0) + 128 * PAGE)[0] = 1;
        exit(63);
    }
    if (wait(&status) != pid || status != -1) {
        fail("intertest", "shrink fault status");
    }
}

static void fork_from_deep_stack_child(int depth, int seed) {
    char buf[1100];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth + i) & 0x7f);
    }
    if (depth > 0) {
        fork_from_deep_stack_child(depth - 1, seed + 1);
    } else {
        int pid = fork();
        int status = 0;
        if (pid < 0) {
            exit(70);
        }
        if (pid == 0) {
            stack_deep(10, seed);
            alloc_cycle(seed + 400, 1);
            exit(71);
        }
        if (wait(&status) != pid || status != 71) {
            exit(72);
        }
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth + i) & 0x7f)) {
            exit(73);
        }
    }
}

static void fork_from_deep_stack(void) {
    int pid = fork();

    expect(pid >= 0, "deep stack fork");
    if (pid == 0) {
        fork_from_deep_stack_child(18, 9);
        exit(74);
    }
    wait_into_stack(pid, 74);
}

static int spawn_exec(const char* path) {
    int pid = fork();

    expect(pid >= 0, "exec fork");
    if (pid == 0) {
        char* h = sbrk(3 * PAGE);
        if (h == (void*)-1) {
            exit(90);
        }
        fill(h, 3 * PAGE, 90);
        alloc_cycle(91, 1);
        stack_deep(12, 91);
        exec(path);
        exit(92);
    }
    return pid;
}

static void exec_after_dirty_vm(void) {
    int pids[9];
    int status = 0;
    int seen[9];
    const char* paths[9] = {
        "/inter_exec_heap",
        "/inter_exec_stack",
        "/inter_exec_failmix",
        "/proc_exec_ok",
        "/proc_exec_chain",
        "/inter_exec_heap",
        "/inter_exec_stack",
        "/proc_exec_once",
        "/inter_exec_failmix",
    };
    int expected[9] = {81, 82, 83, 77, 77, 81, 82, 91, 83};

    puts("intertest: exec after dirty vm\n");
    for (int i = 0; i < 9; i = i + 1) {
        seen[i] = 0;
        pids[i] = spawn_exec(paths[i]);
    }
    for (int done = 0; done < 9; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "exec dirty wait");
        for (int i = 0; i < 9; i = i + 1) {
            if (pid == pids[i]) {
                matched = 1;
                if (seen[i] != 0 || status != expected[i]) {
                    fail("intertest", "exec dirty status");
                }
                seen[i] = 1;
            }
        }
        expect(matched, "exec dirty unknown");
    }
}

static void mixed_worker(int id) {
    char* heap = sbrk((4 + (id % 4)) * PAGE);
    int status = 0;

    if (heap == (void*)-1) {
        exit(100);
    }
    fill(heap, (4 + (id % 4)) * PAGE, id + 10);
    alloc_cycle(id + 20, 2);
    stack_deep(14 + (id % 5), id);

    if ((id % 3) == 0) {
        int pid = fork();
        if (pid < 0) {
            exit(101);
        }
        if (pid == 0) {
            check(heap, (4 + (id % 4)) * PAGE, id + 10, "mixed child heap");
            fill(heap, PAGE, id + 77);
            stack_deep(9, id);
            exit(102 + id);
        }
        if (wait(&status) != pid || status != 102 + id) {
            exit(110);
        }
        check(heap, (4 + (id % 4)) * PAGE, id + 10, "mixed parent heap");
    } else if ((id % 3) == 1) {
        exec("/inter_exec_heap");
        exit(111);
    } else {
        if (sbrk(-PAGE) == (void*)-1) {
            exit(112);
        }
    }
    exit(120 + id);
}

static void concurrent_mixed_tree(void) {
    int pids[WORKERS];
    int seen[WORKERS];
    int status = 0;

    puts("intertest: concurrent mixed tree\n");
    for (int i = 0; i < WORKERS; i = i + 1) {
        seen[i] = 0;
        pids[i] = fork();
        expect(pids[i] >= 0, "mixed worker fork");
        if (pids[i] == 0) {
            mixed_worker(i);
        }
    }
    for (int done = 0; done < WORKERS; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "mixed wait");
        for (int i = 0; i < WORKERS; i = i + 1) {
            if (pid == pids[i]) {
                int expected = ((i % 3) == 1) ? 81 : 120 + i;
                matched = 1;
                if (seen[i] != 0 || status != expected) {
                    fail("intertest", "mixed status");
                }
                seen[i] = 1;
            }
        }
        expect(matched, "mixed unknown");
    }
}

static void wait_copyout_to_lazy_stack(void) {
    int pid;

    puts("intertest: wait copyout stack page\n");
    stack_deep(19, 123);
    pid = fork();
    expect(pid >= 0, "wait lazy stack fork");
    if (pid == 0) {
        stack_deep(16, 77);
        exit(177);
    }
    wait_into_stack(pid, 177);
}

int main(void) {
    fork_after_heap_mutation();
    puts("intertest: fork from deep stack\n");
    fork_from_deep_stack();
    exec_after_dirty_vm();
    concurrent_mixed_tree();
    wait_copyout_to_lazy_stack();
    pass("intertest");
    return 0;
}
