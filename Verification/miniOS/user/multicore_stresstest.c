#include "user.h"

#define CHILDREN 32
#define WAVES 2
#define PAGE 4096

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("multicore_stresstest", msg);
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

static int cpubit(int cpu) {
    if (cpu < 0 || cpu >= 8) {
        return 0;
    }
    return 1 << cpu;
}

static char expected_file_byte(int off) {
    const char pattern[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789  ";
    return pattern[off % (sizeof(pattern) - 1)];
}

static void parent_work(int seed, int* mask) {
    struct procinfo info;
    char* heap;
    char buf[211];
    int fd;
    int total = 0;

    expect(getprocinfo(&info) == 0, "parent info");
    *mask = *mask | cpubit(info.cpu_id);

    heap = malloc((unsigned long)(900 + (seed % 5) * 333));
    expect(heap != 0, "parent malloc");
    for (int i = 0; i < 900 + (seed % 5) * 333; i = i + 1) {
        heap[i] = (char)((seed + i * 7) & 0x7f);
    }
    for (int i = 0; i < 900 + (seed % 5) * 333; i = i + 1) {
        expect(heap[i] == (char)((seed + i * 7) & 0x7f), "parent heap");
    }
    free(heap);

    fd = open("/fsfiles/block512.txt", O_RDONLY);
    expect(fd >= 0, "parent open");
    for (;;) {
        int n = read(fd, buf, sizeof(buf));
        expect(n >= 0, "parent read");
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            expect(buf[i] == expected_file_byte(total + i), "parent file data");
        }
        total = total + n;
    }
    expect(total == 512, "parent file size");
    expect(close(fd) == 0, "parent close");
}

static int spawn_child(void) {
    int pid = fork();

    if (pid < 0) {
        return -1;
    }
    if (pid == 0) {
        exec("/mcstress_child");
        exit(91);
    }
    return pid;
}

int main(void) {
    int global_mask = 0;
    int total_children = 0;
    int exhausted = 0;

    printf("multicore_stresstest: waves %d max_children_per_wave %d\n", WAVES, CHILDREN);
    for (int wave = 0; wave < WAVES; wave = wave + 1) {
        int pids[CHILDREN];
        int seen[CHILDREN];
        int status = 0;
        int spawned = 0;

        for (int i = 0; i < CHILDREN; i = i + 1) {
            seen[i] = 0;
            pids[i] = spawn_child();
            if (pids[i] < 0) {
                exhausted = 1;
                break;
            }
            spawned = spawned + 1;
            total_children = total_children + 1;
            parent_work(wave * 100 + i, &global_mask);
        }
        printf("multicore_stresstest: wave %d spawned %d fork_exhausted %d\n",
               wave, spawned, exhausted);

        for (int done = 0; done < spawned; done = done + 1) {
            int pid = wait(&status);
            int matched = 0;

            expect(pid > 0, "wait stress child");
            for (int i = 0; i < spawned; i = i + 1) {
                if (pid == pids[i]) {
                    expect(seen[i] == 0, "duplicate child wait");
                    seen[i] = 1;
                    matched = 1;
                }
            }
            expect(matched, "unknown stress child");
            expect((status & 128) != 0, "child status tag");
            global_mask = global_mask | (status & 0x7f);
            parent_work(wave * 100 + done + CHILDREN, &global_mask);
        }
    }

    printf("multicore_stresstest: children %d cpu_mask %x cpu_count %d\n",
           total_children, global_mask, bitcount(global_mask));
    expect(total_children >= 64, "not enough children");
    expect(bitcount(global_mask) >= 2, "not multicore");
    expect(wait(0) == -1, "leftover children");
    pass("multicore_stresstest");
    return 0;
}
