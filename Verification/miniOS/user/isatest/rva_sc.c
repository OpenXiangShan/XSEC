#include "../user.h"

typedef unsigned int u32;
typedef unsigned long u64;
typedef int s32;
typedef long s64;

#define LEN(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define SLOTS 16
#define ROUNDS 12000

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
static int failures;

static const u32 wvals[] = {
    0, 1, 2, 0x7f, 0x80, 0xffff, 0x7fffffff, 0x80000000,
    0x80000001, 0xffffffff, 0xaaaaaaaa, 0x55555555, 0x01234567, 0x89abcdef,
};

static const u64 dvals[] = {
    0, 1, 2, 0x7f, 0x80, 0xffffffffUL, 0x100000000UL,
    0x7fffffffffffffffUL, 0x8000000000000000UL, 0x8000000000000001UL,
    0xffffffffffffffffUL, 0xaaaaaaaaaaaaaaaaUL, 0x5555555555555555UL,
    0x0123456789abcdefUL, 0xfedcba9876543210UL,
};

static u64 sx32(u32 x) {
    return (u64)(s64)(s32)x;
}

static void bad(const char* tag, u64 got, u64 exp) {
    failures = failures + 1;
    if (failures < 40) {
        fprintf(2, "rva_sc: %s got %p expect %p\n", tag, got, exp);
    }
}

static void ck(const char* tag, u64 got, u64 exp) {
    if (got != exp) {
        bad(tag, got, exp);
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
    default:      return 0;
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
    default:      return 0;
    }
}

#define AMOW(fn, insn)                                      \
    static u64 fn(volatile u32* p, u64 v) {                 \
        u64 r;                                              \
        asm volatile(".option push\n.option norvc\n"        \
                     insn " %0, %2, (%1)\n.option pop"      \
                     : "=r"(r) : "r"(p), "r"(v) : "memory"); \
        return r;                                           \
    }

#define AMOD(fn, insn)                                      \
    static u64 fn(volatile u64* p, u64 v) {                 \
        u64 r;                                              \
        asm volatile(".option push\n.option norvc\n"        \
                     insn " %0, %2, (%1)\n.option pop"      \
                     : "=r"(r) : "r"(p), "r"(v) : "memory"); \
        return r;                                           \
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
AMOW(amoswap_w_aq, "amoswap.w.aq")
AMOW(amoadd_w_rl, "amoadd.w.rl")
AMOW(amoxor_w_aqrl, "amoxor.w.aqrl")

AMOD(amoswap_d, "amoswap.d")
AMOD(amoadd_d, "amoadd.d")
AMOD(amoxor_d, "amoxor.d")
AMOD(amoand_d, "amoand.d")
AMOD(amoor_d, "amoor.d")
AMOD(amomin_d, "amomin.d")
AMOD(amomax_d, "amomax.d")
AMOD(amominu_d, "amominu.d")
AMOD(amomaxu_d, "amomaxu.d")
AMOD(amoswap_d_aq, "amoswap.d.aq")
AMOD(amoadd_d_rl, "amoadd.d.rl")
AMOD(amoxor_d_aqrl, "amoxor.d.aqrl")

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

static int lrsc_w(volatile u32* p, u64 v, u64* loaded, int mode) {
    u64 old;
    u64 st;

    if (mode == 0) {
        asm volatile(".option push\n.option norvc\n"
                     "lr.w %0, (%2)\n"
                     "sc.w %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    } else if (mode == 1) {
        asm volatile(".option push\n.option norvc\n"
                     "lr.w.aq %0, (%2)\n"
                     "sc.w.rl %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    } else {
        asm volatile(".option push\n.option norvc\n"
                     "lr.w.aqrl %0, (%2)\n"
                     "sc.w.aqrl %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    }
    *loaded = old;
    return (int)st;
}

static int lrsc_d(volatile u64* p, u64 v, u64* loaded, int mode) {
    u64 old;
    u64 st;

    if (mode == 0) {
        asm volatile(".option push\n.option norvc\n"
                     "lr.d %0, (%2)\n"
                     "sc.d %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    } else if (mode == 1) {
        asm volatile(".option push\n.option norvc\n"
                     "lr.d.aq %0, (%2)\n"
                     "sc.d.rl %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    } else {
        asm volatile(".option push\n.option norvc\n"
                     "lr.d.aqrl %0, (%2)\n"
                     "sc.d.aqrl %1, %3, (%2)\n.option pop"
                     : "=&r"(old), "=&r"(st) : "r"(p), "r"(v) : "memory");
    }
    *loaded = old;
    return (int)st;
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

static void lrscw_case(volatile u32* p, u32 old, u32 newv, int mode) {
    u64 loaded = 0;
    int st = 1;

    *p = old;
    for (int i = 0; i < 1000 && st != 0; i = i + 1) {
        st = lrsc_w(p, newv, &loaded, mode);
    }
    ck("lrsc.w status", st, 0);
    ck("lr.w value", loaded, sx32(old));
    ck("sc.w value", *p, newv);
    st = sc_w_only(p, old ^ newv ^ 0x13579bdfU);
    if (st == 0) {
        bad("sc.w no reservation", 0, 1);
    }
    ck("failed sc.w kept memory", *p, newv);
}

static void lrscd_case(volatile u64* p, u64 old, u64 newv, int mode) {
    u64 loaded = 0;
    int st = 1;

    *p = old;
    for (int i = 0; i < 1000 && st != 0; i = i + 1) {
        st = lrsc_d(p, newv, &loaded, mode);
    }
    ck("lrsc.d status", st, 0);
    ck("lr.d value", loaded, old);
    ck("sc.d value", *p, newv);
    st = sc_d_only(p, old ^ newv ^ 0x13579bdf2468ace0UL);
    if (st == 0) {
        bad("sc.d no reservation", 0, 1);
    }
    ck("failed sc.d kept memory", *p, newv);
}

__attribute__((optimize("O0")))
static void table_tests(void) {
    for (int op = 0; op < OP_NR; op = op + 1) {
        for (int i = 0; i < LEN(wvals); i = i + 1) {
            for (int j = 0; j < LEN(wvals); j = j + 1) {
                int s = 2 + ((op * 3 + i * 5 + j) % (SLOTS - 4));
                u32 old = wvals[i];
                u32 arg = wvals[j];
                wmem[s - 1] = 0x13579bdfU;
                wmem[s] = old;
                wmem[s + 1] = 0x2468ace0U;
                ck("amo.w old", amow(op, &wmem[s], arg), sx32(old));
                ck("amo.w mem", wmem[s], modelw(op, old, arg));
                ck("amo.w guard0", wmem[s - 1], 0x13579bdfU);
                ck("amo.w guard1", wmem[s + 1], 0x2468ace0U);
            }
        }
        for (int i = 0; i < LEN(dvals); i = i + 1) {
            for (int j = 0; j < LEN(dvals); j = j + 1) {
                int s = 2 + ((op * 3 + i * 5 + j) % (SLOTS - 4));
                u64 old = dvals[i];
                u64 arg = dvals[j];
                dmem[s - 1] = 0x13579bdf2468ace0UL;
                dmem[s] = old;
                dmem[s + 1] = 0xfedcba9876543210UL;
                ck("amo.d old", amod(op, &dmem[s], arg), old);
                ck("amo.d mem", dmem[s], modeld(op, old, arg));
                ck("amo.d guard0", dmem[s - 1], 0x13579bdf2468ace0UL);
                ck("amo.d guard1", dmem[s + 1], 0xfedcba9876543210UL);
            }
        }
    }
}

__attribute__((optimize("O0")))
static void lrsc_tests(void) {
    for (int mode = 0; mode < 3; mode = mode + 1) {
        for (int i = 0; i < LEN(wvals); i = i + 1) {
            for (int j = 0; j < LEN(wvals); j = j + 1) {
                lrscw_case(&wmem[(i + j + mode) % SLOTS],
                           wvals[i], wvals[j] ^ 0xa5a5a5a5U, mode);
            }
        }
        for (int i = 0; i < LEN(dvals); i = i + 1) {
            for (int j = 0; j < LEN(dvals); j = j + 1) {
                lrscd_case(&dmem[(i + j + mode) % SLOTS],
                           dvals[i], dvals[j] ^ 0xa5a5a5a55a5a5a5aUL, mode);
            }
        }
    }
}

static void suffix_tests(void) {
    wmem[0] = 0x80000000U;
    ck("amoswap.w.aq old", amoswap_w_aq(&wmem[0], 0x11111111U), sx32(0x80000000U));
    ck("amoswap.w.aq mem", wmem[0], 0x11111111U);
    ck("amoadd.w.rl old", amoadd_w_rl(&wmem[0], 0x7fffffffU), sx32(0x11111111U));
    ck("amoadd.w.rl mem", wmem[0], 0x91111110U);
    ck("amoxor.w.aqrl old", amoxor_w_aqrl(&wmem[0], 0xffffffffU), sx32(0x91111110U));
    ck("amoxor.w.aqrl mem", wmem[0], 0x6eeeeeefU);

    dmem[0] = 0x8000000000000000UL;
    ck("amoswap.d.aq old", amoswap_d_aq(&dmem[0], 0x1111111111111111UL), 0x8000000000000000UL);
    ck("amoswap.d.aq mem", dmem[0], 0x1111111111111111UL);
    ck("amoadd.d.rl old", amoadd_d_rl(&dmem[0], 0x7fffffffffffffffUL), 0x1111111111111111UL);
    ck("amoadd.d.rl mem", dmem[0], 0x9111111111111110UL);
    ck("amoxor.d.aqrl old", amoxor_d_aqrl(&dmem[0], 0xffffffffffffffffUL), 0x9111111111111110UL);
    ck("amoxor.d.aqrl mem", dmem[0], 0x6eeeeeeeeeeeeeefUL);
}

__attribute__((optimize("O0")))
static void mixed_stress(void) {
    u32 mw[SLOTS];
    u64 md[SLOTS];
    u64 st = 0x9e3779b97f4a7c15UL;

    for (int i = 0; i < SLOTS; i = i + 1) {
        mw[i] = wvals[i % LEN(wvals)] ^ (u32)(i * 0x01010101U);
        md[i] = dvals[i % LEN(dvals)] ^ (0x0101010101010101UL * (u64)i);
        wmem[i] = mw[i];
        dmem[i] = md[i];
    }

    for (int r = 0; r < ROUNDS; r = r + 1) {
        int s;
        int op;
        u64 arg;

        st = st * 6364136223846793005UL + 1442695040888963407UL;
        s = (int)((st >> 16) & (SLOTS - 1));
        op = (int)((st >> 24) % OP_NR);
        arg = st ^ (st >> 17) ^ (st << 9);

        if (st & 1) {
            u64 old = md[s];
            ck("mix amo.d old", amod(op, &dmem[s], arg), old);
            md[s] = modeld(op, old, arg);
            ck("mix amo.d mem", dmem[s], md[s]);
        } else {
            u32 old = mw[s];
            u32 warg = (u32)arg;
            ck("mix amo.w old", amow(op, &wmem[s], warg), sx32(old));
            mw[s] = modelw(op, old, warg);
            ck("mix amo.w mem", wmem[s], mw[s]);
        }

        if ((r & 255) == 0) {
            int ws = (s + 3) & (SLOTS - 1);
            int ds = (s + 5) & (SLOTS - 1);
            u32 nw = (u32)(st >> 32);
            u64 nd = st ^ 0xd1b54a32d192ed03UL;
            lrscw_case(&wmem[ws], mw[ws], nw, r % 3);
            lrscd_case(&dmem[ds], md[ds], nd, r % 3);
            mw[ws] = nw;
            md[ds] = nd;
        }
    }
}

int main(void) {
    printf("rva_sc: RV32A/RV64A single-core single-process test\n");
    suffix_tests();
    lrsc_tests();
    table_tests();
    mixed_stress();
    if (failures != 0) {
        fprintf(2, "rva_sc: FAIL: %d failures\n", failures);
        exit(1);
    }
    pass("rva_sc");
    return 0;
}
