#include "../user.h"

typedef unsigned int u32;
typedef unsigned long u64;
typedef long s64;

static int failures;

static void check64(const char* name, u64 got, u64 expect, u64 a, u64 b) {
    if (got != expect) {
        failures = failures + 1;
        fprintf(2, "rvi_arith: %s got %p expect %p a=%p b=%p\n",
                name, got, expect, a, b);
    }
}

static u64 sext32(u32 x) {
    return (u64)(s64)(int)x;
}

static u64 op_add(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "add %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sub(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sub %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sll(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sll %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_srl(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "srl %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sra(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sra %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_slt(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "slt %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sltu(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sltu %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_addw(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "addw %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_subw(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "subw %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sllw(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sllw %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_srlw(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "srlw %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_sraw(u64 a, u64 b) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sraw %0, %1, %2\n"
                 ".option pop" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static u64 op_addi_m2048(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "addi %0, %1, -2048\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_addi_p2047(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "addi %0, %1, 2047\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_slti_0(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "slti %0, %1, 0\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_sltiu_1(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sltiu %0, %1, 1\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_xori_m1(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "xori %0, %1, -1\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_ori_0x55(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "ori %0, %1, 0x55\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_andi_0x0ff(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "andi %0, %1, 0x0ff\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_slli_13(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "slli %0, %1, 13\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_srli_17(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "srli %0, %1, 17\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_srai_17(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "srai %0, %1, 17\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_addiw_m1(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "addiw %0, %1, -1\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_slliw_7(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "slliw %0, %1, 7\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_srliw_7(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "srliw %0, %1, 7\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

static u64 op_sraiw_7(u64 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "sraiw %0, %1, 7\n"
                 ".option pop" : "=r"(r) : "r"(a));
    return r;
}

__attribute__((optimize("O0")))
static void test_rv64_register_ops(void) {
    static const u64 vals[] = {
        0x0000000000000000UL,
        0x0000000000000001UL,
        0x0000000000000002UL,
        0x0000000000000007UL,
        0x000000000000001fUL,
        0x0000000000000020UL,
        0x000000000000003fUL,
        0x0000000000000040UL,
        0x00000000000007ffUL,
        0x0000000000000800UL,
        0x000000007fffffffUL,
        0x0000000080000000UL,
        0x00000000ffffffffUL,
        0x0000000100000000UL,
        0x7fffffffffffffffUL,
        0x8000000000000000UL,
        0xffffffffffffffffUL,
        0xaaaaaaaaaaaaaaaaUL,
        0x5555555555555555UL,
        0x0123456789abcdefUL,
        0xfedcba9876543210UL,
    };

    for (int i = 0; i < (int)(sizeof(vals) / sizeof(vals[0])); i = i + 1) {
        for (int j = 0; j < (int)(sizeof(vals) / sizeof(vals[0])); j = j + 1) {
            u64 a = vals[i];
            u64 b = vals[j];
            int sh = (int)(b & 63);

            check64("add", op_add(a, b), a + b, a, b);
            check64("sub", op_sub(a, b), a - b, a, b);
            check64("sll", op_sll(a, b), a << sh, a, b);
            check64("srl", op_srl(a, b), a >> sh, a, b);
            check64("sra", op_sra(a, b), (u64)((s64)a >> sh), a, b);
            check64("slt", op_slt(a, b), ((s64)a < (s64)b) ? 1 : 0, a, b);
            check64("sltu", op_sltu(a, b), (a < b) ? 1 : 0, a, b);
        }
    }
}

__attribute__((optimize("O0")))
static void test_rv64_immediate_ops(void) {
    static const u64 vals[] = {
        0x0000000000000000UL,
        0x0000000000000001UL,
        0x00000000000000ffUL,
        0x000000007fffffffUL,
        0x0000000080000000UL,
        0x00000000ffffffffUL,
        0x7fffffffffffffffUL,
        0x8000000000000000UL,
        0xffffffffffffffffUL,
        0x0123456789abcdefUL,
    };

    for (int i = 0; i < (int)(sizeof(vals) / sizeof(vals[0])); i = i + 1) {
        u64 a = vals[i];
        check64("addi -2048", op_addi_m2048(a), a - 2048UL, a, 0);
        check64("addi 2047", op_addi_p2047(a), a + 2047UL, a, 0);
        check64("slti 0", op_slti_0(a), ((s64)a < 0) ? 1 : 0, a, 0);
        check64("sltiu 1", op_sltiu_1(a), (a < 1) ? 1 : 0, a, 1);
        check64("xori -1", op_xori_m1(a), ~a, a, 0);
        check64("ori 0x55", op_ori_0x55(a), a | 0x55UL, a, 0x55);
        check64("andi 0xff", op_andi_0x0ff(a), a & 0xffUL, a, 0xff);
        check64("slli 13", op_slli_13(a), a << 13, a, 13);
        check64("srli 17", op_srli_17(a), a >> 17, a, 17);
        check64("srai 17", op_srai_17(a), (u64)((s64)a >> 17), a, 17);
    }
}

__attribute__((optimize("O0")))
static void test_rv32_word_ops(void) {
    static const u64 vals[] = {
        0x0000000000000000UL,
        0x0000000000000001UL,
        0x000000000000001fUL,
        0x0000000000000020UL,
        0x000000007fffffffUL,
        0x0000000080000000UL,
        0x00000000ffffffffUL,
        0xffffffff00000000UL,
        0xffffffffffffffffUL,
        0xaaaaaaaaaaaaaaaaUL,
        0x5555555555555555UL,
        0x0123456789abcdefUL,
        0xfedcba9876543210UL,
    };

    for (int i = 0; i < (int)(sizeof(vals) / sizeof(vals[0])); i = i + 1) {
        for (int j = 0; j < (int)(sizeof(vals) / sizeof(vals[0])); j = j + 1) {
            u64 a = vals[i];
            u64 b = vals[j];
            u32 aw = (u32)a;
            u32 bw = (u32)b;
            int sh = (int)(bw & 31U);

            check64("addw", op_addw(a, b), sext32(aw + bw), a, b);
            check64("subw", op_subw(a, b), sext32(aw - bw), a, b);
            check64("sllw", op_sllw(a, b), sext32(aw << sh), a, b);
            check64("srlw", op_srlw(a, b), sext32(aw >> sh), a, b);
            check64("sraw", op_sraw(a, b), sext32((u32)((int)aw >> sh)), a, b);
        }

        check64("addiw -1", op_addiw_m1(vals[i]), sext32((u32)vals[i] - 1U), vals[i], 0);
        check64("slliw 7", op_slliw_7(vals[i]), sext32((u32)vals[i] << 7), vals[i], 7);
        check64("srliw 7", op_srliw_7(vals[i]), sext32((u32)vals[i] >> 7), vals[i], 7);
        check64("sraiw 7", op_sraiw_7(vals[i]), sext32((u32)((int)(u32)vals[i] >> 7)), vals[i], 7);
    }
}

int main(void) {
    test_rv64_register_ops();
    test_rv64_immediate_ops();
    test_rv32_word_ops();

    if (failures != 0) {
        fprintf(2, "rvi_arith: FAIL: %d failures\n", failures);
        exit(1);
    }
    pass("rvi_arith");
    return 0;
}
