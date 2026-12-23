#include "user.h"

#define CHILDREN 16
#define WAVES 3

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("multicoretest", msg);
    }
}

static int bitcount(int x) {
    int n = 0;
    while (x != 0) {
        n = n + (x & 1);
        x = x >> 1;
    }
    return n;
}

static int spawn_child(void) {
    int pid = fork();

    expect(pid >= 0, "fork child");
    if (pid == 0) {
        exec("/multicore_child");
        exit(77);
    }
    return pid;
}

static void parent_work(int wave, int idx, int* parent_mask) {
    struct procinfo info;
    char* p;

    expect(getprocinfo(&info) == 0, "parent info");
    if (info.cpu_id >= 0 && info.cpu_id < 8) {
        *parent_mask = *parent_mask | (1 << info.cpu_id);
    }
    p = malloc((unsigned long)(256 + wave * 31 + idx * 17));
    expect(p != 0, "parent malloc");
    for (int i = 0; i < 256 + wave * 31 + idx * 17; i = i + 1) {
        p[i] = (char)((wave + idx + i) & 0x7f);
    }
    free(p);
}

int main(void) {
    int global_mask = 0;
    int parent_mask = 0;
    int total_children = 0;

    puts("multicoretest: spawning exec workers\n");
    for (int wave = 0; wave < WAVES; wave = wave + 1) {
        int pids[CHILDREN];
        int seen[CHILDREN];
        int status = 0;

        for (int i = 0; i < CHILDREN; i = i + 1) {
            seen[i] = 0;
            pids[i] = spawn_child();
            total_children = total_children + 1;
            parent_work(wave, i, &parent_mask);
        }

        for (int done = 0; done < CHILDREN; done = done + 1) {
            int pid = wait(&status);
            int matched = 0;

            expect(pid > 0, "wait child");
            for (int i = 0; i < CHILDREN; i = i + 1) {
                if (pid == pids[i]) {
                    matched = 1;
                    expect(seen[i] == 0, "duplicate child");
                    seen[i] = 1;
                }
            }
            expect(matched, "unknown child");
            expect((status & 128) != 0, "child status tag");
            global_mask = global_mask | (status & 0x7f);
            parent_work(wave, done + CHILDREN, &parent_mask);
        }
    }

    global_mask = global_mask | parent_mask;
    puts("multicoretest: children ");
    putint(total_children);
    puts(" cpu_mask ");
    putint(global_mask);
    puts(" cpu_count ");
    putint(bitcount(global_mask));
    puts("\n");

    expect(total_children == CHILDREN * WAVES, "child count");
    expect(global_mask != 0, "empty cpu mask");
    expect(bitcount(global_mask) >= 2, "not multicore");
    expect(wait(0) == -1, "leftover children");
    pass("multicoretest");
    return 0;
}
