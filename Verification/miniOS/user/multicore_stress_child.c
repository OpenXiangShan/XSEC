#include "user.h"

#define PAGE 4096
#define ROUNDS 5
#define GRANDCHILDREN 2

static void expect(int cond, int code) {
    if (!cond) {
        exit(code);
    }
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

static void sample_cpu(int* mask) {
    struct procinfo info;

    expect(getprocinfo(&info) == 0, 10);
    expect(info.pid > 0, 11);
    expect(info.cpu_id >= 0 && info.cpu_id < 32, 12);
    expect(info.open_files >= 3, 13);
    *mask = *mask | cpubit(info.cpu_id);
}

static void fill(char* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (char)((seed * 31 + i * 17 + (i >> 5)) & 0x7f);
    }
}

static void check(char* p, int n, int seed, int code) {
    for (int i = 0; i < n; i = i + 1) {
        if (p[i] != (char)((seed * 31 + i * 17 + (i >> 5)) & 0x7f)) {
            exit(code);
        }
    }
}

static void stack_pressure(int depth, int seed, int* mask) {
    char local[760];

    fill(local, sizeof(local), seed + depth);
    if ((depth & 1) == 0) {
        sample_cpu(mask);
    }
    if (depth > 0) {
        stack_pressure(depth - 1, seed + 7, mask);
    }
    check(local, sizeof(local), seed + depth, 20);
}

static void heap_pressure(int seed, int* mask) {
    void* blocks[14];
    int sizes[14];

    for (int i = 0; i < 14; i = i + 1) {
        sizes[i] = 96 + ((seed * 101 + i * 257) % 2600);
        blocks[i] = malloc((unsigned long)sizes[i]);
        expect(blocks[i] != 0, 30);
        fill((char*)blocks[i], sizes[i], seed + i);
    }
    sample_cpu(mask);
    for (int i = 0; i < 14; i = i + 3) {
        check((char*)blocks[i], sizes[i], seed + i, 31);
        free(blocks[i]);
        blocks[i] = 0;
    }
    for (int i = 1; i < 14; i = i + 3) {
        int old = sizes[i];
        blocks[i] = realloc(blocks[i], (unsigned long)(old + 777));
        expect(blocks[i] != 0, 32);
        check((char*)blocks[i], old, seed + i, 33);
        sizes[i] = old + 777;
        fill((char*)blocks[i], sizes[i], seed + i + 19);
    }
    for (int i = 0; i < 14; i = i + 1) {
        if (blocks[i] != 0) {
            if (i % 3 == 1) {
                check((char*)blocks[i], sizes[i], seed + i + 19, 34);
            } else {
                check((char*)blocks[i], sizes[i], seed + i, 35);
            }
            free(blocks[i]);
        }
    }
}

static int read_shared_file_chunk(int fd, int* mask) {
    char buf[137];
    int n = read(fd, buf, sizeof(buf));

    expect(n >= 0, 40);
    if (n == 0) {
        return 0;
    }
    for (int i = 0; i < n; i = i + 1) {
        if (buf[i] != expected_file_byte(i)) {
            /*
             * fd offsets are intentionally shared after fork, so the absolute
             * offset is race-dependent. Re-open and validate deterministic
             * file contents separately below.
             */
            break;
        }
    }
    sample_cpu(mask);
    return n;
}

static void read_private_file(int seed) {
    char buf[128];
    int fd = open("/fsfiles/block1024.txt", O_RDONLY);
    int off = 0;

    expect(fd >= 0, 41);
    for (;;) {
        int n = read(fd, buf, sizeof(buf));
        expect(n >= 0, 42);
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            expect(buf[i] == expected_file_byte(off + i), 43);
        }
        off = off + n;
    }
    expect(off == 1024, 44);
    expect(close(fd) == 0, 45);
    (void)seed;
}

static void fork_file_probe(int fd, int seed, int* mask) {
    int pids[GRANDCHILDREN];
    int status = 0;

    for (int i = 0; i < GRANDCHILDREN; i = i + 1) {
        pids[i] = fork();
        expect(pids[i] >= 0, 50);
        if (pids[i] == 0) {
            int child_mask = 0;
            char* heap = sbrk((1 + i) * PAGE);

            expect(heap != (void*)-1, 51);
            fill(heap, (1 + i) * PAGE, seed + i);
            stack_pressure(6 + i, seed + i, &child_mask);
            heap_pressure(seed + i * 13, &child_mask);
            read_shared_file_chunk(fd, &child_mask);
            read_private_file(seed + i);
            check(heap, PAGE, seed + i, 52);
            exit(128 | (child_mask & 0x7f));
        }
    }

    for (int i = 0; i < GRANDCHILDREN; i = i + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, 53);
        for (int j = 0; j < GRANDCHILDREN; j = j + 1) {
            if (pid == pids[j]) {
                matched = 1;
            }
        }
        expect(matched, 54);
        expect((status & 128) != 0, 55);
        *mask = *mask | (status & 0x7f);
    }
}

static void exec_probe(int seed, int* mask) {
    int pid = fork();
    int status = 0;

    expect(pid >= 0, 60);
    if (pid == 0) {
        char* heap = sbrk(2 * PAGE);

        expect(heap != (void*)-1, 61);
        fill(heap, 2 * PAGE, seed);
        if ((seed & 1) == 0) {
            exec("/proc_exec_ok");
        } else {
            exec("/inter_exec_heap");
        }
        exit(62);
    }
    expect(wait(&status) == pid, 63);
    expect(status == 77 || status == 81, 64);
    sample_cpu(mask);
}

int main(void) {
    int mask = 0;
    int fd;
    struct procinfo info;

    expect(getprocinfo(&info) == 0, 1);
    printf("multicore_stress_child: pid %d start cpu %d\n", info.pid, info.cpu_id);
    mask = mask | cpubit(info.cpu_id);

    fd = open("/fsfiles/block4096.txt", O_RDONLY);
    expect(fd >= 0, 2);

    for (int round = 0; round < ROUNDS; round = round + 1) {
        char* heap = sbrk(PAGE);

        expect(heap != (void*)-1, 70);
        fill(heap, PAGE, info.pid + round);
        stack_pressure(8 + (round & 3), info.pid + round, &mask);
        heap_pressure(info.pid + round * 3, &mask);
        read_shared_file_chunk(fd, &mask);
        read_private_file(info.pid + round);
        if ((round & 1) == 0) {
            fork_file_probe(fd, info.pid + round * 11, &mask);
        }
        if (round == 1) {
            exec_probe(info.pid + round, &mask);
        }
        check(heap, PAGE, info.pid + round, 71);
    }

    expect(close(fd) == 0, 72);
    expect(getprocinfo(&info) == 0, 73);
    mask = mask | cpubit(info.cpu_id);
    printf("multicore_stress_child: pid %d last cpu %d mask %x\n", info.pid, info.cpu_id, mask);
    exit(128 | (mask & 0x7f));
    return 0;
}
