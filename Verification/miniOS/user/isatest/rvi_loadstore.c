#include "../user.h"

typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long u64;
typedef signed char s8;
typedef short s16;
typedef int s32;
typedef long s64;

#define CHILDREN 12
#define WAVES 3
#define BUFSZ 384
#define ROUNDS 48

static int cpubit(int cpu) {
    if (cpu < 0 || cpu >= 8) {
        return 0;
    }
    return 1 << cpu;
}

static int bitcount(int x) {
    int n = 0;

    while (x != 0) {
        n = n + (x & 1);
        x = x >> 1;
    }
    return n;
}

static void child_fail(int code, const char* msg) {
    fprintf(2, "rvi_loadstore: child fail %d: %s\n", code, msg);
    exit(code);
}

static void parent_expect(int cond, const char* msg) {
    if (!cond) {
        fail("rvi_loadstore", msg);
    }
}

static u64 mask_for_size(int size) {
    if (size == 8) {
        return ~0UL;
    }
    return (1UL << (size * 8)) - 1UL;
}

static u64 read_le(const volatile u8* p, int size) {
    u64 v = 0;

    for (int i = 0; i < size; i = i + 1) {
        v = v | ((u64)p[i] << (8 * i));
    }
    return v;
}

static void check_store_bytes(const volatile u8* p, int size, u64 value, int code) {
    u64 got = read_le(p, size);
    u64 expect = value & mask_for_size(size);

    if (got != expect) {
        fprintf(2, "rvi_loadstore: store size %d got %p expect %p\n",
                size, got, expect);
        exit(code);
    }
}

static void check_value(const char* name, u64 got, u64 expect, int code) {
    if (got != expect) {
        fprintf(2, "rvi_loadstore: %s got %p expect %p\n", name, got, expect);
        exit(code);
    }
}

static u64 sext(u64 value, int bits) {
    u64 sign = 1UL << (bits - 1);

    return (value ^ sign) - sign;
}

static u64 load_lb(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lb %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_lbu(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lbu %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_lh(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lh %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_lhu(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lhu %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_lw(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lw %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_lwu(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "lwu %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static u64 load_ld(const volatile void* p) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "ld %0, 0(%1)\n"
                 ".option pop" : "=r"(r) : "r"(p) : "memory");
    return r;
}

static void store_sb(volatile void* p, u64 v) {
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sb %1, 0(%0)\n"
                 ".option pop" :: "r"(p), "r"(v) : "memory");
}

static void store_sh(volatile void* p, u64 v) {
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sh %1, 0(%0)\n"
                 ".option pop" :: "r"(p), "r"(v) : "memory");
}

static void store_sw(volatile void* p, u64 v) {
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sw %1, 0(%0)\n"
                 ".option pop" :: "r"(p), "r"(v) : "memory");
}

static void store_sd(volatile void* p, u64 v) {
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sd %1, 0(%0)\n"
                 ".option pop" :: "r"(p), "r"(v) : "memory");
}

static void fill_pattern(volatile u8* p, int n, int seed) {
    for (int i = 0; i < n; i = i + 1) {
        p[i] = (u8)((seed * 131 + i * 17 + (i >> 3)) & 0xff);
    }
}

__attribute__((optimize("O0")))
static void run_load_checks(volatile u8* buf, int seed) {
    for (int round = 0; round < ROUNDS; round = round + 1) {
        int base = 16 + (((seed * 19 + round * 23) % 6) * 16);
        volatile u8* p = buf + base;
        u64 b0;
        u64 h0;
        u64 w0;
        u64 d0;

        fill_pattern(buf, BUFSZ, seed + round);
        b0 = read_le(p + 3, 1);
        h0 = read_le(p + 5, 2);
        w0 = read_le(p + 7, 4);
        d0 = read_le(p + 9, 8);

        check_value("lb", load_lb(p + 3), sext(b0, 8), 20);
        check_value("lbu", load_lbu(p + 3), b0, 21);
        check_value("lh misaligned", load_lh(p + 5), sext(h0, 16), 22);
        check_value("lhu misaligned", load_lhu(p + 5), h0, 23);
        check_value("lw misaligned", load_lw(p + 7), sext(w0, 32), 24);
        check_value("lwu misaligned", load_lwu(p + 7), w0, 25);
        check_value("ld misaligned", load_ld(p + 9), d0, 26);

        h0 = read_le(p + 6, 2);
        w0 = read_le(p + 8, 4);
        d0 = read_le(p + 16, 8);
        check_value("lh aligned", load_lh(p + 6), sext(h0, 16), 27);
        check_value("lhu aligned", load_lhu(p + 6), h0, 28);
        check_value("lw aligned", load_lw(p + 8), sext(w0, 32), 29);
        check_value("lwu aligned", load_lwu(p + 8), w0, 30);
        check_value("ld aligned", load_ld(p + 16), d0, 31);
    }
}

__attribute__((optimize("O0")))
static void run_store_checks(volatile u8* buf, int seed) {
    static const u64 values[] = {
        0x0000000000000000UL,
        0xffffffffffffffffUL,
        0x0123456789abcdefUL,
        0xfedcba9876543210UL,
        0x8000000080000000UL,
        0x7fffffff7fffffffUL,
    };

    for (int round = 0; round < ROUNDS; round = round + 1) {
        int base = 32 + (((seed * 29 + round * 31) % 6) * 16);
        volatile u8* p = buf + base;
        u64 v = values[(seed + round) % (int)(sizeof(values) / sizeof(values[0]))];

        fill_pattern(buf, BUFSZ, seed + round + 1000);
        store_sb(p + 3, v);
        check_store_bytes(p + 3, 1, v, 40);

        fill_pattern(buf, BUFSZ, seed + round + 1100);
        store_sh(p + 5, v);
        check_store_bytes(p + 5, 2, v, 41);

        fill_pattern(buf, BUFSZ, seed + round + 1200);
        store_sw(p + 7, v);
        check_store_bytes(p + 7, 4, v, 42);

        fill_pattern(buf, BUFSZ, seed + round + 1300);
        store_sd(p + 9, v);
        check_store_bytes(p + 9, 8, v, 43);

        fill_pattern(buf, BUFSZ, seed + round + 1400);
        store_sh(p + 6, v);
        store_sw(p + 8, v ^ 0x55aa55aa55aa55aaUL);
        store_sd(p + 16, v + 0x1020304050607080UL);
        check_store_bytes(p + 6, 2, v, 44);
        check_store_bytes(p + 8, 4, v ^ 0x55aa55aa55aa55aaUL, 45);
        check_store_bytes(p + 16, 8, v + 0x1020304050607080UL, 46);
    }
}

static void child_main(int read_fd, int seed) {
    volatile u8 stack_buf[BUFSZ];
    u8* heap_buf;
    char token;
    int mask = 0;
    struct procinfo info;

    if (read(read_fd, &token, 1) != 1) {
        child_fail(10, "start gate");
    }
    close(read_fd);

    if (getprocinfo(&info) != 0) {
        child_fail(11, "getprocinfo start");
    }
    mask = mask | cpubit(info.cpu_id);

    heap_buf = malloc(BUFSZ + 32);
    if (heap_buf == 0) {
        child_fail(12, "malloc");
    }

    run_load_checks(stack_buf, seed);
    run_store_checks(stack_buf, seed);
    run_load_checks((volatile u8*)heap_buf, seed + 211);
    run_store_checks((volatile u8*)heap_buf, seed + 211);

    if (getprocinfo(&info) != 0) {
        child_fail(13, "getprocinfo finish");
    }
    mask = mask | cpubit(info.cpu_id);
    free(heap_buf);
    exit(128 | (mask & 0x7f));
}

static int spawn_child(int read_fd, int write_fd, int seed) {
    int pid = fork();

    parent_expect(pid >= 0, "fork child");
    if (pid == 0) {
        close(write_fd);
        child_main(read_fd, seed);
        exit(99);
    }
    return pid;
}

int main(void) {
    int global_mask = 0;
    int total_children = 0;

    printf("rvi_loadstore: waves %d children_per_wave %d\n", WAVES, CHILDREN);
    for (int wave = 0; wave < WAVES; wave = wave + 1) {
        int fds[2];
        int pids[CHILDREN];
        int seen[CHILDREN];
        int status = 0;

        parent_expect(pipe(fds) == 0, "pipe");
        for (int i = 0; i < CHILDREN; i = i + 1) {
            seen[i] = 0;
            pids[i] = spawn_child(fds[0], fds[1], wave * 1000 + i * 37);
            total_children = total_children + 1;
        }
        close(fds[0]);

        for (int i = 0; i < CHILDREN; i = i + 1) {
            char token = (char)i;
            parent_expect(write(fds[1], &token, 1) == 1, "release child");
        }
        close(fds[1]);

        for (int done = 0; done < CHILDREN; done = done + 1) {
            int pid = wait(&status);
            int matched = 0;

            parent_expect(pid > 0, "wait child");
            for (int i = 0; i < CHILDREN; i = i + 1) {
                if (pid == pids[i]) {
                    parent_expect(seen[i] == 0, "duplicate child");
                    seen[i] = 1;
                    matched = 1;
                }
            }
            parent_expect(matched, "unknown child");
            parent_expect((status & 128) != 0, "child failed");
            global_mask = global_mask | (status & 0x7f);
        }
    }

    printf("rvi_loadstore: children %d cpu_mask %x cpu_count %d\n",
           total_children, global_mask, bitcount(global_mask));
    parent_expect(total_children == CHILDREN * WAVES, "child count");
    parent_expect(global_mask != 0, "empty cpu mask");
    parent_expect(bitcount(global_mask) >= 2, "not multicore");
    parent_expect(wait(0) == -1, "leftover children");

    pass("rvi_loadstore");
    return 0;
}
