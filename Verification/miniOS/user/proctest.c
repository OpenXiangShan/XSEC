#include "user.h"

#define MANY_CHILDREN 24
#define REUSE_ROUNDS 3
#define EXEC_CHILDREN 8
#define NESTED_ROOTS 6

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("proctest", msg);
    }
}

static void touch_stack(int depth, int seed) {
    char buf[700];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth * 13 + i) & 0x7f);
    }
    if (depth > 0) {
        touch_stack(depth - 1, seed + 1);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth * 13 + i) & 0x7f)) {
            fail("proctest", "stack corrupt");
        }
    }
}

static void touch_heap(int seed, int bytes) {
    char* p = sbrk(bytes);

    if (p == (void*)-1) {
        fail("proctest", "heap grow");
    }
    for (int i = 0; i < bytes; i = i + 1) {
        p[i] = (char)((seed + i * 5) & 0x7f);
    }
    for (int i = 0; i < bytes; i = i + 1) {
        if (p[i] != (char)((seed + i * 5) & 0x7f)) {
            fail("proctest", "heap corrupt");
        }
    }
}

static int spawn_exec(const char* path) {
    int pid = fork();

    expect(pid >= 0, "fork exec child");
    if (pid == 0) {
        int ret = exec(path);
        puts("proctest: exec failed ");
        puts(path);
        puts(" ret ");
        putint(ret);
        puts("\n");
        exit(120);
    }
    return pid;
}

static void many_exit_statuses(void) {
    int pids[MANY_CHILDREN];
    int seen[MANY_CHILDREN];
    int status = 0;

    puts("proctest: many fork/exit\n");
    for (int i = 0; i < MANY_CHILDREN; i = i + 1) {
        seen[i] = 0;
        pids[i] = fork();
        expect(pids[i] >= 0, "many fork");
        if (pids[i] == 0) {
            touch_heap(10 + i, 1024 + (i % 5) * 333);
            touch_stack(5 + (i % 4), i);
            exit(10 + i);
        }
    }

    for (int done = 0; done < MANY_CHILDREN; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "many wait");
        for (int i = 0; i < MANY_CHILDREN; i = i + 1) {
            if (pid == pids[i]) {
                matched = 1;
                if (seen[i] != 0 || status != 10 + i) {
                    fail("proctest", "many status");
                }
                seen[i] = 1;
            }
        }
        expect(matched, "many unknown pid");
    }
    expect(wait(0) == -1, "wait no children");
}

static void process_slot_reuse(void) {
    int status = 0;

    puts("proctest: process slot reuse\n");
    for (int round = 0; round < REUSE_ROUNDS; round = round + 1) {
        for (int i = 0; i < MANY_CHILDREN; i = i + 1) {
            int pid = fork();
            expect(pid >= 0, "reuse fork");
            if (pid == 0) {
                touch_heap(round * 31 + i, 512);
                exit(40 + round);
            }
            expect(wait(&status) == pid, "reuse wait pid");
            expect(status == 40 + round, "reuse status");
        }
    }
}

static void exec_tests(void) {
    int pids[EXEC_CHILDREN];
    int status = 0;
    int seen[EXEC_CHILDREN];

    puts("proctest: exec cases\n");
    pids[0] = spawn_exec("/proc_exec_ok");
    pids[1] = spawn_exec("/proc_exec_chain");
    pids[2] = spawn_exec("/proc_exec_fail");
    pids[3] = spawn_exec("/proc_exec_ok");
    pids[4] = spawn_exec("/proc_exec_fail");
    pids[5] = spawn_exec("/proc_exec_chain");
    pids[6] = spawn_exec("/proc_exec_once");
    pids[7] = spawn_exec("/proc_exec_ok");

    for (int i = 0; i < EXEC_CHILDREN; i = i + 1) {
        seen[i] = 0;
    }
    for (int done = 0; done < EXEC_CHILDREN; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "exec wait");
        for (int i = 0; i < EXEC_CHILDREN; i = i + 1) {
            if (pid == pids[i]) {
                int expected = 77;
                matched = 1;
                if (i == 2 || i == 4) {
                    expected = 66;
                } else if (i == 6) {
                    expected = 91;
                }
                if (seen[i] != 0 || status != expected) {
                    fail("proctest", "exec status");
                }
                seen[i] = 1;
            }
        }
        expect(matched, "exec unknown pid");
    }
}

static void nested_wait_tree(void) {
    int roots[NESTED_ROOTS];
    int status = 0;

    puts("proctest: nested wait tree\n");
    for (int i = 0; i < NESTED_ROOTS; i = i + 1) {
        roots[i] = fork();
        expect(roots[i] >= 0, "nested root fork");
        if (roots[i] == 0) {
            int local[3];
            int st = 0;

            for (int j = 0; j < 3; j = j + 1) {
                local[j] = fork();
                if (local[j] < 0) {
                    exit(130);
                }
                if (local[j] == 0) {
                    touch_heap(i * 17 + j, 1536);
                    touch_stack(7, i + j);
                    exit(70 + i * 3 + j);
                }
            }

            for (int waited = 0; waited < 3; waited = waited + 1) {
                int pid = wait(&st);
                int ok = 0;

                if (pid < 0) {
                    exit(131);
                }
                for (int j = 0; j < 3; j = j + 1) {
                    if (pid == local[j] && st == 70 + i * 3 + j) {
                        ok = 1;
                    }
                }
                if (!ok) {
                    exit(132);
                }
            }
            if (wait(0) != -1) {
                exit(133);
            }
            exit(100 + i);
        }
    }

    for (int done = 0; done < NESTED_ROOTS; done = done + 1) {
        int pid = wait(&status);
        int ok = 0;

        expect(pid > 0, "nested parent wait");
        for (int i = 0; i < NESTED_ROOTS; i = i + 1) {
            if (pid == roots[i] && status == 100 + i) {
                ok = 1;
            }
        }
        expect(ok, "nested root status");
    }
}

static void grandchildren_not_waitable(void) {
    int status = 0;
    int pid = fork();

    expect(pid >= 0, "grandparent fork");
    if (pid == 0) {
        int gpid = fork();
        if (gpid < 0) {
            exit(141);
        }
        if (gpid == 0) {
            touch_stack(5, 9);
            exit(88);
        }
        if (wait(&status) != gpid || status != 88) {
            exit(142);
        }
        if (wait(0) != -1) {
            exit(143);
        }
        exit(55);
    }
    expect(wait(&status) == pid, "grandparent wait");
    expect(status == 55, "grandparent status");
    expect(wait(0) == -1, "grandchild not direct");
}

static void fork_exec_replacement(void) {
    int status = 0;
    int pid = fork();

    expect(pid >= 0, "replacement fork");
    if (pid == 0) {
        char* p = sbrk(4096);
        if (p == (void*)-1) {
            exit(151);
        }
        p[0] = 99;
        exec("/proc_exec_once");
        exit(152);
    }
    expect(wait(&status) == pid, "replacement wait");
    expect(status == 91, "replacement status");
}

int main(void) {
    many_exit_statuses();
    process_slot_reuse();
    exec_tests();
    nested_wait_tree();
    puts("proctest: direct child wait only\n");
    grandchildren_not_waitable();
    puts("proctest: exec replacement\n");
    fork_exec_replacement();
    pass("proctest");
    return 0;
}
