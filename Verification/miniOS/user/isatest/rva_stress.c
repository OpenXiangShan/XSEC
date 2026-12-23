#include "../user.h"

typedef unsigned int u32;
typedef unsigned long u64;
typedef int s32;
typedef long s64;

#define SLOTS 64
#define CHILDREN 12
#define WAVES 4
#define ROUNDS 16000
#define LRSC_RETRY 256

enum {
    OP_SWAP,
    OP_ADD,
    OP_XOR,
    OP_AND,
    OP_OR,
    OP_MIN,
    OP_MAX,
    OP_MINU,
    OP_MAXU,
    OP_NR,
};

static volatile u32 wmem[SLOTS] __attribute__((aligned(64)));
static volatile u64 dmem[SLOTS] __attribute__((aligned(64)));
static u32 wmodel[SLOTS];
static u64 dmodel[SLOTS];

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

static u64 sx32(u32 x) {
    return (u64)(s64)(s32)x;
}

static u64 step(u64* state) {
    *state = *state * 6364136223846793005UL + 1442695040888963407UL;
    return *state;
}

static void die(int code, const char* msg, u64 got, u64 expect) {
    fprintf(2, "rva_stress: fail %d %s got %p expect %p\n", code, msg, got, expect);
    exit(code);
}

static void expect64(int cond, int code, const char* msg, u64 got, u64 expect) {
    if (!cond) {
        die(code, msg, got, expect);
    }
}

static u32 modelw(int op, u32 old, u32 arg) {
    switch (op) {
    case OP_SWAP: return arg;
    case OP_ADD:  return old + arg;
    case OP_XOR:  return old ^ arg;
    case OP_AND:  return old & arg;
    case OP_OR:   return old | arg;
    case OP_MIN:  return ((s32)old < (s32)arg) ? old : arg;
    case OP_MAX:  return ((s32)old > (s32)arg) ? old : arg;
    case OP_MINU: return old < arg ? old : arg;
    case OP_MAXU: return old > arg ? old : arg;
    default:      return old;
    }
}

static u64 modeld(int op, u64 old, u64 arg) {
    switch (op) {
    case OP_SWAP: return arg;
    case OP_ADD:  return old + arg;
    case OP_XOR:  return old ^ arg;
    case OP_AND:  return old & arg;
    case OP_OR:   return old | arg;
    case OP_MIN:  return ((s64)old < (s64)arg) ? old : arg;
    case OP_MAX:  return ((s64)old > (s64)arg) ? old : arg;
    case OP_MINU: return old < arg ? old : arg;
    case OP_MAXU: return old > arg ? old : arg;
    default:      return old;
    }
}

#define AMOW(fn, insn)                                      \
static u64 fn(volatile u32* p, u64 v) {                     \
    u64 r;                                                  \
    asm volatile(".option push\n.option norvc\n"            \
                 insn " %0, %2, (%1)\n.option pop"          \
                 : "=r"(r) : "r"(p), "r"(v) : "memory");   \
    return r;                                               \
}

#define AMOD(fn, insn)                                      \
static u64 fn(volatile u64* p, u64 v) {                     \
    u64 r;                                                  \
    asm volatile(".option push\n.option norvc\n"            \
                 insn " %0, %2, (%1)\n.option pop"          \
                 : "=r"(r) : "r"(p), "r"(v) : "memory");   \
    return r;                                               \
}

AMOW(amoswap_w, "amoswap.w")
AMOW(amoadd_w, "amoadd.w")
AMOW(amoxor_w, "amoxor.w")
AMOW(amoand_w, "amoand.w")
AMOW(amoor_w, "amoor.w")
AMOW(amomin_w, "amomin.w")
AMOW(amomax_w, "amomax.w")
AMOW(amominu_w, "amominu.w")
AMOW(amomaxu_w, "amomaxu.w")
AMOW(amoswap_w_aqrl, "amoswap.w.aqrl")
AMOW(amoadd_w_aqrl, "amoadd.w.aqrl")

AMOD(amoswap_d, "amoswap.d")
AMOD(amoadd_d, "amoadd.d")
AMOD(amoxor_d, "amoxor.d")
AMOD(amoand_d, "amoand.d")
AMOD(amoor_d, "amoor.d")
AMOD(amomin_d, "amomin.d")
AMOD(amomax_d, "amomax.d")
AMOD(amominu_d, "amominu.d")
AMOD(amomaxu_d, "amomaxu.d")
AMOD(amoswap_d_aqrl, "amoswap.d.aqrl")
AMOD(amoadd_d_aqrl, "amoadd.d.aqrl")

static u64 amow(int op, volatile u32* p, u64 v) {
    switch (op) {
    case OP_SWAP: return amoswap_w(p, v);
    case OP_ADD:  return amoadd_w(p, v);
    case OP_XOR:  return amoxor_w(p, v);
    case OP_AND:  return amoand_w(p, v);
    case OP_OR:   return amoor_w(p, v);
    case OP_MIN:  return amomin_w(p, v);
    case OP_MAX:  return amomax_w(p, v);
    case OP_MINU: return amominu_w(p, v);
    case OP_MAXU: return amomaxu_w(p, v);
    default:      return 0;
    }
}

static u64 amod(int op, volatile u64* p, u64 v) {
    switch (op) {
    case OP_SWAP: return amoswap_d(p, v);
    case OP_ADD:  return amoadd_d(p, v);
    case OP_XOR:  return amoxor_d(p, v);
    case OP_AND:  return amoand_d(p, v);
    case OP_OR:   return amoor_d(p, v);
    case OP_MIN:  return amomin_d(p, v);
    case OP_MAX:  return amomax_d(p, v);
    case OP_MINU: return amominu_d(p, v);
    case OP_MAXU: return amomaxu_d(p, v);
    default:      return 0;
    }
}

static int lrsc_add_w(volatile u32* p, u32 add, u32* old_out, int mode) {
    u64 old;
    u64 tmp;
    u64 st;

    for (int i = 0; i < LRSC_RETRY; i = i + 1) {
        if (mode == 0) {
            asm volatile(".option push\n.option norvc\n"
                         "lr.w %0, (%3)\n"
                         "addw %1, %0, %4\n"
                         "sc.w %2, %1, (%3)\n.option pop"
                         : "=&r"(old), "=&r"(tmp), "=&r"(st)
                         : "r"(p), "r"((u64)add) : "memory");
        } else {
            asm volatile(".option push\n.option norvc\n"
                         "lr.w.aq %0, (%3)\n"
                         "addw %1, %0, %4\n"
                         "sc.w.rl %2, %1, (%3)\n.option pop"
                         : "=&r"(old), "=&r"(tmp), "=&r"(st)
                         : "r"(p), "r"((u64)add) : "memory");
        }
        if (st == 0) {
            *old_out = (u32)old;
            return 0;
        }
    }
    return -1;
}

static int lrsc_xor_d(volatile u64* p, u64 x, u64* old_out, int mode) {
    u64 old;
    u64 tmp;
    u64 st;

    for (int i = 0; i < LRSC_RETRY; i = i + 1) {
        if (mode == 0) {
            asm volatile(".option push\n.option norvc\n"
                         "lr.d %0, (%3)\n"
                         "xor %1, %0, %4\n"
                         "sc.d %2, %1, (%3)\n.option pop"
                         : "=&r"(old), "=&r"(tmp), "=&r"(st)
                         : "r"(p), "r"(x) : "memory");
        } else {
            asm volatile(".option push\n.option norvc\n"
                         "lr.d.aqrl %0, (%3)\n"
                         "xor %1, %0, %4\n"
                         "sc.d.aqrl %2, %1, (%3)\n.option pop"
                         : "=&r"(old), "=&r"(tmp), "=&r"(st)
                         : "r"(p), "r"(x) : "memory");
        }
        if (st == 0) {
            *old_out = old;
            return 0;
        }
    }
    return -1;
}

static int sc_w_only(volatile u32* p, u64 v) {
    u64 st;
    asm volatile(".option push\n.option norvc\n"
                 "sc.w %0, %2, (%1)\n.option pop"
                 : "=r"(st) : "r"(p), "r"(v) : "memory");
    return (int)st;
}

static int sc_d_only(volatile u64* p, u64 v) {
    u64 st;
    asm volatile(".option push\n.option norvc\n"
                 "sc.d %0, %2, (%1)\n.option pop"
                 : "=r"(st) : "r"(p), "r"(v) : "memory");
    return (int)st;
}

static void sample_cpu(int* mask) {
    struct procinfo info;

    expect64(getprocinfo(&info) == 0, 80, "getprocinfo", 0, 0);
    *mask = *mask | cpubit(info.cpu_id);
}

static void init_state(int seed) {
    u64 st = 0x9e3779b97f4a7c15UL ^ (u64)seed;

    for (int i = 0; i < SLOTS; i = i + 1) {
        st = step(&st);
        wmodel[i] = (u32)(st ^ (st >> 32));
        dmodel[i] = st ^ (0x0101010101010101UL * (u64)i);
        wmem[i] = wmodel[i];
        dmem[i] = dmodel[i];
    }
}

static void stress_worker(int seed) {
    u64 st = 0xd1b54a32d192ed03UL ^ (u64)seed;
    int mask = 0;

    init_state(seed);
    sample_cpu(&mask);

    for (int r = 0; r < ROUNDS; r = r + 1) {
        int ws;
        int ds;
        int op;
        u32 warg;
        u64 darg;
        u32 wold;
        u64 dold;

        st = step(&st);
        ws = (int)((st >> 8) & (SLOTS - 1));
        ds = (int)((st >> 17) & (SLOTS - 1));
        op = (int)((st >> 29) % OP_NR);
        warg = (u32)(st ^ (st >> 33));
        darg = st ^ (st << 11) ^ (st >> 7);

        wold = wmodel[ws];
        {
            u64 got = amow(op, &wmem[ws], warg);
            expect64(got == sx32(wold), 10, "amo.w old", got, sx32(wold));
        }
        wmodel[ws] = modelw(op, wold, warg);
        expect64(wmem[ws] == wmodel[ws], 11, "amo.w mem", wmem[ws], wmodel[ws]);

        dold = dmodel[ds];
        expect64(amod(op, &dmem[ds], darg) == dold, 12, "amo.d old", dmem[ds], dold);
        dmodel[ds] = modeld(op, dold, darg);
        expect64(dmem[ds] == dmodel[ds], 13, "amo.d mem", dmem[ds], dmodel[ds]);

        if ((r & 3) == 0) {
            u32 gotw = 0;
            int s = (ws + 5) & (SLOTS - 1);
            u32 add = (u32)(st >> 19);
            expect64(lrsc_add_w(&wmem[s], add, &gotw, r & 1) == 0, 20, "lrsc.w retry", 0, 0);
            expect64(gotw == wmodel[s], 21, "lr.w old", gotw, wmodel[s]);
            wmodel[s] = wmodel[s] + add;
            expect64(wmem[s] == wmodel[s], 22, "sc.w mem", wmem[s], wmodel[s]);
        }

        if ((r & 7) == 0) {
            u64 gotd = 0;
            int s = (ds + 9) & (SLOTS - 1);
            u64 x = st ^ 0xa5a5a5a55a5a5a5aUL;
            expect64(lrsc_xor_d(&dmem[s], x, &gotd, (r >> 3) & 1) == 0, 30, "lrsc.d retry", 0, 0);
            expect64(gotd == dmodel[s], 31, "lr.d old", gotd, dmodel[s]);
            dmodel[s] = dmodel[s] ^ x;
            expect64(dmem[s] == dmodel[s], 32, "sc.d mem", dmem[s], dmodel[s]);
        }

        if ((r & 127) == 0) {
            int s = (ws + ds + r) & (SLOTS - 1);
            u32 oldw = wmodel[s];
            u64 oldd = dmodel[s];
            u32 neww = oldw ^ (u32)st;
            u64 newd = oldd + st;

            expect64(amoswap_w_aqrl(&wmem[s], neww) == sx32(oldw), 40, "amoswap.w.aqrl", 0, sx32(oldw));
            wmodel[s] = neww;
            expect64(amoadd_w_aqrl(&wmem[s], 1) == sx32(neww), 41, "amoadd.w.aqrl", 0, sx32(neww));
            wmodel[s] = wmodel[s] + 1;
            expect64(wmem[s] == wmodel[s], 42, "aqrl w mem", wmem[s], wmodel[s]);

            expect64(amoswap_d_aqrl(&dmem[s], newd) == oldd, 43, "amoswap.d.aqrl", 0, oldd);
            dmodel[s] = newd;
            expect64(amoadd_d_aqrl(&dmem[s], 1) == newd, 44, "amoadd.d.aqrl", 0, newd);
            dmodel[s] = dmodel[s] + 1;
            expect64(dmem[s] == dmodel[s], 45, "aqrl d mem", dmem[s], dmodel[s]);

            expect64(sc_w_only(&wmem[s], oldw) != 0, 46, "bare sc.w", 0, 1);
            expect64(sc_d_only(&dmem[s], oldd) != 0, 47, "bare sc.d", 0, 1);
            expect64(wmem[s] == wmodel[s], 48, "failed sc.w mem", wmem[s], wmodel[s]);
            expect64(dmem[s] == dmodel[s], 49, "failed sc.d mem", dmem[s], dmodel[s]);
        }

        if ((r & 511) == 0) {
            sample_cpu(&mask);
        }
    }

    for (int i = 0; i < SLOTS; i = i + 1) {
        expect64(wmem[i] == wmodel[i], 60, "final w", wmem[i], wmodel[i]);
        expect64(dmem[i] == dmodel[i], 61, "final d", dmem[i], dmodel[i]);
    }
    sample_cpu(&mask);
    exit(128 | (mask & 0x7f));
}

int main(void) {
    int global_mask = 0;
    int total = 0;

    printf("rva_stress: waves %d children %d rounds %d\n", WAVES, CHILDREN, ROUNDS);
    for (int wave = 0; wave < WAVES; wave = wave + 1) {
        int pids[CHILDREN];
        int seen[CHILDREN];
        int spawned = 0;
        int status = 0;

        for (int i = 0; i < CHILDREN; i = i + 1) {
            seen[i] = 0;
            pids[i] = fork();
            if (pids[i] < 0) {
                break;
            }
            if (pids[i] == 0) {
                stress_worker(wave * 1000 + i * 37 + 11);
            }
            spawned = spawned + 1;
            total = total + 1;
        }

        printf("rva_stress: wave %d spawned %d\n", wave, spawned);
        for (int done = 0; done < spawned; done = done + 1) {
            int pid = wait(&status);
            int matched = 0;

            if (pid <= 0) {
                fail("rva_stress", "wait");
            }
            for (int i = 0; i < spawned; i = i + 1) {
                if (pid == pids[i]) {
                    if (seen[i] != 0) {
                        fail("rva_stress", "duplicate wait");
                    }
                    seen[i] = 1;
                    matched = 1;
                }
            }
            if (!matched) {
                fail("rva_stress", "unknown child");
            }
            if ((status & 128) == 0) {
                fprintf(2, "rva_stress: child %d failed status %d\n", pid, status);
                fail("rva_stress", "child status");
            }
            global_mask = global_mask | (status & 0x7f);
        }
    }

    printf("rva_stress: workers %d cpu_mask %x cpu_count %d\n",
           total, global_mask, bitcount(global_mask));
    if (total < WAVES * CHILDREN) {
        fail("rva_stress", "fork exhaustion");
    }
    if (bitcount(global_mask) < 2) {
        fail("rva_stress", "not multicore");
    }
    if (wait(0) != -1) {
        fail("rva_stress", "leftover child");
    }
    pass("rva_stress");
    return 0;
}
