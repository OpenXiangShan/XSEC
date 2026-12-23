#include "user.h"

#define PAGE 4096
#define SAMPLES 96

static void expect(int cond, int code) {
    if (!cond) {
        exit(code);
    }
}

static int cpumask_bit(int cpu) {
    if (cpu < 0 || cpu >= 8) {
        return 0;
    }
    return 1 << cpu;
}

static void sample_info(int* mask, int* last_cpu) {
    struct procinfo info;

    expect(getprocinfo(&info) == 0, 20);
    expect(info.pid > 0, 21);
    expect(info.cpu_id >= 0 && info.cpu_id < 32, 22);
    expect(info.heap_size >= info.heap_start, 23);
    expect(info.stack_top > info.stack_base, 24);
    expect(info.open_files >= 2, 25);
    *mask = *mask | cpumask_bit(info.cpu_id);
    *last_cpu = info.cpu_id;
}

static void fill(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (char)((seed + i * 29 + (i >> 4)) & 0x7f);
    }
}

static void check(char* p, int n, int seed, int code) {
    for (int i = 0; i < n; i = i + 1) {
        if (p[i] != (char)((seed + i * 29 + (i >> 4)) & 0x7f)) {
            exit(code);
        }
    }
}

static void stack_spin(int depth, int seed, int* mask, int* last_cpu) {
    char buf[850];

    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        buf[i] = (char)((seed + depth + i) & 0x7f);
    }
    if ((depth & 3) == 0) {
        sample_info(mask, last_cpu);
    }
    if (depth > 0) {
        stack_spin(depth - 1, seed + 3, mask, last_cpu);
    }
    for (int i = 0; i < (int)sizeof(buf); i = i + 1) {
        if (buf[i] != (char)((seed + depth + i) & 0x7f)) {
            exit(30);
        }
    }
}

static void alloc_spin(int seed, int* mask, int* last_cpu) {
    void* ptrs[12];
    int sizes[12];

    for (int round = 0; round < 4; round = round + 1) {
        for (int i = 0; i < 12; i = i + 1) {
            sizes[i] = 128 + ((seed * 37 + round * 271 + i * 199) % 2048);
            ptrs[i] = malloc((unsigned long)sizes[i]);
            expect(ptrs[i] != 0, 31);
            fill((char*)ptrs[i], sizes[i], seed + round + i);
        }
        sample_info(mask, last_cpu);
        for (int i = 0; i < 12; i = i + 2) {
            check((char*)ptrs[i], sizes[i], seed + round + i, 32);
            free(ptrs[i]);
            ptrs[i] = 0;
        }
        for (int i = 1; i < 12; i = i + 2) {
            int old = sizes[i];
            ptrs[i] = realloc(ptrs[i], (unsigned long)(old + 333));
            expect(ptrs[i] != 0, 33);
            check((char*)ptrs[i], old, seed + round + i, 34);
            sizes[i] = old + 333;
            fill((char*)ptrs[i], sizes[i], seed + round + i + 17);
        }
        for (int i = 1; i < 12; i = i + 2) {
            check((char*)ptrs[i], sizes[i], seed + round + i + 17, 35);
            free(ptrs[i]);
        }
    }
}

static void child_fork_probe(int seed, int* mask, int* last_cpu) {
    int pid = fork();
    int status = 0;

    if (pid < 0) {
        sample_info(mask, last_cpu);
        return;
    }
    if (pid == 0) {
        int child_mask = 0;
        int cpu = -1;
        char* p = sbrk(2 * PAGE);

        expect(p != (void*)-1, 41);
        fill(p, 2 * PAGE, seed + 51);
        stack_spin(9, seed, &child_mask, &cpu);
        check(p, 2 * PAGE, seed + 51, 42);
        exit(100 + (child_mask & 0x7));
    }
    expect(wait(&status) == pid, 43);
    expect(status >= 100 && status < 108, 44);
    *mask = *mask | (status - 100);
    sample_info(mask, last_cpu);
}

int main(void) {
    int mask = 0;
    int last_cpu = -1;
    struct procinfo before;
    struct procinfo after;

    expect(getprocinfo(&before) == 0, 10);
    expect(before.pid > 0, 11);
    mask = mask | cpumask_bit(before.cpu_id);
    printf("multicore_child: pid %d start cpu %d\n", before.pid, before.cpu_id);

    char* heap = sbrk(5 * PAGE);
    expect(heap != (void*)-1, 12);
    fill(heap, 5 * PAGE, before.pid);

    for (int i = 0; i < SAMPLES; i = i + 1) {
        sample_info(&mask, &last_cpu);
        if ((i % 8) == 0) {
            stack_spin(8, before.pid + i, &mask, &last_cpu);
        }
        if ((i % 6) == 0) {
            alloc_spin(before.pid + i, &mask, &last_cpu);
        }
        if ((i % 16) == 0) {
            child_fork_probe(before.pid + i, &mask, &last_cpu);
        }
    }

    check(heap, PAGE, before.pid, 13);
    expect(getprocinfo(&after) == 0, 14);
    expect(after.pid == before.pid, 15);
    expect(after.heap_size >= before.heap_size + 5 * PAGE, 16);
    expect(last_cpu >= 0, 17);
    mask = mask | cpumask_bit(after.cpu_id);
    printf("multicore_child: pid %d last cpu %d mask %x\n", after.pid, after.cpu_id, mask);

    exit(128 | (mask & 0x7f));
    return 0;
}
