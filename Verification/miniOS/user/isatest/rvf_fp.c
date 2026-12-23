#include "../user.h"

typedef unsigned int u32;
typedef unsigned long u64;
typedef int s32;
typedef long s64;

#define RVF_ROUNDS 512

static int failures;
static u64 pattern[32];
static u64 snapshot[32];
static u32 spattern[32];

void load_fp_regs(const u64* src);
u64 store_fp_regs(u64* dst);

asm(
    ".globl load_fp_regs\n"
    "load_fp_regs:\n"
    "fld f0, 0(a0)\n"
    "fld f1, 8(a0)\n"
    "fld f2, 16(a0)\n"
    "fld f3, 24(a0)\n"
    "fld f4, 32(a0)\n"
    "fld f5, 40(a0)\n"
    "fld f6, 48(a0)\n"
    "fld f7, 56(a0)\n"
    "fld f8, 64(a0)\n"
    "fld f9, 72(a0)\n"
    "fld f10, 80(a0)\n"
    "fld f11, 88(a0)\n"
    "fld f12, 96(a0)\n"
    "fld f13, 104(a0)\n"
    "fld f14, 112(a0)\n"
    "fld f15, 120(a0)\n"
    "fld f16, 128(a0)\n"
    "fld f17, 136(a0)\n"
    "fld f18, 144(a0)\n"
    "fld f19, 152(a0)\n"
    "fld f20, 160(a0)\n"
    "fld f21, 168(a0)\n"
    "fld f22, 176(a0)\n"
    "fld f23, 184(a0)\n"
    "fld f24, 192(a0)\n"
    "fld f25, 200(a0)\n"
    "fld f26, 208(a0)\n"
    "fld f27, 216(a0)\n"
    "fld f28, 224(a0)\n"
    "fld f29, 232(a0)\n"
    "fld f30, 240(a0)\n"
    "fld f31, 248(a0)\n"
    "li t0, 0x9f\n"
    "csrw fcsr, t0\n"
    "ret\n"
    ".globl store_fp_regs\n"
    "store_fp_regs:\n"
    "fsd f0, 0(a0)\n"
    "fsd f1, 8(a0)\n"
    "fsd f2, 16(a0)\n"
    "fsd f3, 24(a0)\n"
    "fsd f4, 32(a0)\n"
    "fsd f5, 40(a0)\n"
    "fsd f6, 48(a0)\n"
    "fsd f7, 56(a0)\n"
    "fsd f8, 64(a0)\n"
    "fsd f9, 72(a0)\n"
    "fsd f10, 80(a0)\n"
    "fsd f11, 88(a0)\n"
    "fsd f12, 96(a0)\n"
    "fsd f13, 104(a0)\n"
    "fsd f14, 112(a0)\n"
    "fsd f15, 120(a0)\n"
    "fsd f16, 128(a0)\n"
    "fsd f17, 136(a0)\n"
    "fsd f18, 144(a0)\n"
    "fsd f19, 152(a0)\n"
    "fsd f20, 160(a0)\n"
    "fsd f21, 168(a0)\n"
    "fsd f22, 176(a0)\n"
    "fsd f23, 184(a0)\n"
    "fsd f24, 192(a0)\n"
    "fsd f25, 200(a0)\n"
    "fsd f26, 208(a0)\n"
    "fsd f27, 216(a0)\n"
    "fsd f28, 224(a0)\n"
    "fsd f29, 232(a0)\n"
    "fsd f30, 240(a0)\n"
    "fsd f31, 248(a0)\n"
    "csrr a0, fcsr\n"
    "ret\n");

static void clear_fcsr(void) {
    asm volatile("csrw fcsr, zero" ::: "memory");
}

static u32 low32(u64 x) {
    return (u32)x;
}

static void check_u64(int id, u64 got, u64 expect) {
    if (got != expect) {
        if (failures < 24) {
            fprintf(2, "rvf_fp: check %d got %p expect %p\n", id, got, expect);
        }
        failures = failures + 1;
    }
}

static void check_u32(int id, u32 got, u32 expect) {
    check_u64(id, (u64)got, (u64)expect);
}

static void check_s64(int id, s64 got, s64 expect) {
    check_u64(id, (u64)got, (u64)expect);
}

#define DEF_BIN_S(fn, insn) \
static u32 fn(u32 a, u32 b) { \
    u64 r; \
    asm volatile(".option push\n" \
                 ".option norvc\n" \
                 "fmv.w.x f0, %1\n" \
                 "fmv.w.x f1, %2\n" \
                 insn " f2, f0, f1, rne\n" \
                 "fmv.x.w %0, f2\n" \
                 ".option pop" \
                 : "=r"(r) \
                 : "r"((u64)a), "r"((u64)b) \
                 : "f0", "f1", "f2", "memory"); \
    return low32(r); \
}

DEF_BIN_S(op_fadd_s, "fadd.s")
DEF_BIN_S(op_fsub_s, "fsub.s")
DEF_BIN_S(op_fmul_s, "fmul.s")
DEF_BIN_S(op_fdiv_s, "fdiv.s")

#define DEF_FMA_S(fn, insn) \
static u32 fn(u32 a, u32 b, u32 c) { \
    u64 r; \
    asm volatile(".option push\n" \
                 ".option norvc\n" \
                 "fmv.w.x f0, %1\n" \
                 "fmv.w.x f1, %2\n" \
                 "fmv.w.x f2, %3\n" \
                 insn " f3, f0, f1, f2, rne\n" \
                 "fmv.x.w %0, f3\n" \
                 ".option pop" \
                 : "=r"(r) \
                 : "r"((u64)a), "r"((u64)b), "r"((u64)c) \
                 : "f0", "f1", "f2", "f3", "memory"); \
    return low32(r); \
}

DEF_FMA_S(op_fmadd_s, "fmadd.s")
DEF_FMA_S(op_fmsub_s, "fmsub.s")
DEF_FMA_S(op_fnmsub_s, "fnmsub.s")
DEF_FMA_S(op_fnmadd_s, "fnmadd.s")

static u32 op_fsqrt_s(u32 a) {
    u64 r;
    asm volatile(".option push\n"
                 ".option norvc\n"
                 "fmv.w.x f0, %1\n"
                 "fsqrt.s f1, f0, rne\n"
                 "fmv.x.w %0, f1\n"
                 ".option pop"
                 : "=r"(r)
                 : "r"((u64)a)
                 : "f0", "f1", "memory");
    return low32(r);
}

#define DEF_SIGN_S(fn, insn) \
static u32 fn(u32 a, u32 b) { \
    u64 r; \
    asm volatile("fmv.w.x f0, %1\n" \
                 "fmv.w.x f1, %2\n" \
                 insn " f2, f0, f1\n" \
                 "fmv.x.w %0, f2\n" \
                 : "=r"(r) \
                 : "r"((u64)a), "r"((u64)b) \
                 : "f0", "f1", "f2", "memory"); \
    return low32(r); \
}

DEF_SIGN_S(op_fsgnj_s, "fsgnj.s")
DEF_SIGN_S(op_fsgnjn_s, "fsgnjn.s")
DEF_SIGN_S(op_fsgnjx_s, "fsgnjx.s")
DEF_SIGN_S(op_fmin_s, "fmin.s")
DEF_SIGN_S(op_fmax_s, "fmax.s")

static u32 op_flw_fsw(u32 a) {
    u32 in = a;
    u32 out = 0;
    asm volatile("flw f0, 0(%1)\n"
                 "fsw f0, 0(%2)\n"
                 : "=m"(out)
                 : "r"(&in), "r"(&out), "m"(in)
                 : "f0", "memory");
    return out;
}

static u32 op_fmv_w_x(u32 a) {
    u64 r;
    asm volatile("fmv.w.x f0, %1\n"
                 "fmv.x.w %0, f0\n"
                 : "=r"(r)
                 : "r"((u64)a)
                 : "f0", "memory");
    return low32(r);
}

#define DEF_CMP_S(fn, insn) \
static u64 fn(u32 a, u32 b) { \
    u64 r; \
    asm volatile("fmv.w.x f0, %1\n" \
                 "fmv.w.x f1, %2\n" \
                 insn " %0, f0, f1\n" \
                 : "=r"(r) \
                 : "r"((u64)a), "r"((u64)b) \
                 : "f0", "f1", "memory"); \
    return r; \
}

DEF_CMP_S(op_feq_s, "feq.s")
DEF_CMP_S(op_flt_s, "flt.s")
DEF_CMP_S(op_fle_s, "fle.s")

static u64 op_fclass_s(u32 a) {
    u64 r;
    asm volatile("fmv.w.x f0, %1\n"
                 "fclass.s %0, f0\n"
                 : "=r"(r)
                 : "r"((u64)a)
                 : "f0", "memory");
    return r;
}

#define DEF_FCVT_FROM_S(fn, insn, rm, type) \
static type fn(u32 a) { \
    type r; \
    asm volatile("fmv.w.x f0, %1\n" \
                 insn " %0, f0, " rm "\n" \
                 : "=r"(r) \
                 : "r"((u64)a) \
                 : "f0", "memory"); \
    return r; \
}

DEF_FCVT_FROM_S(op_fcvt_w_s_rtz, "fcvt.w.s", "rtz", s64)
DEF_FCVT_FROM_S(op_fcvt_w_s_rne, "fcvt.w.s", "rne", s64)
DEF_FCVT_FROM_S(op_fcvt_wu_s_rtz, "fcvt.wu.s", "rtz", u64)
DEF_FCVT_FROM_S(op_fcvt_wu_s_rne, "fcvt.wu.s", "rne", u64)
DEF_FCVT_FROM_S(op_fcvt_l_s_rtz, "fcvt.l.s", "rtz", s64)
DEF_FCVT_FROM_S(op_fcvt_l_s_rne, "fcvt.l.s", "rne", s64)
DEF_FCVT_FROM_S(op_fcvt_lu_s_rtz, "fcvt.lu.s", "rtz", u64)
DEF_FCVT_FROM_S(op_fcvt_lu_s_rne, "fcvt.lu.s", "rne", u64)

#define DEF_FCVT_TO_S(fn, insn, rm, type) \
static u32 fn(type a) { \
    u64 r; \
    asm volatile(insn " f0, %1, " rm "\n" \
                 "fmv.x.w %0, f0\n" \
                 : "=r"(r) \
                 : "r"(a) \
                 : "f0", "memory"); \
    return low32(r); \
}

DEF_FCVT_TO_S(op_fcvt_s_w_rne, "fcvt.s.w", "rne", s64)
DEF_FCVT_TO_S(op_fcvt_s_w_rtz, "fcvt.s.w", "rtz", s64)
DEF_FCVT_TO_S(op_fcvt_s_wu_rne, "fcvt.s.wu", "rne", u64)
DEF_FCVT_TO_S(op_fcvt_s_wu_rtz, "fcvt.s.wu", "rtz", u64)
DEF_FCVT_TO_S(op_fcvt_s_l_rne, "fcvt.s.l", "rne", s64)
DEF_FCVT_TO_S(op_fcvt_s_l_rtz, "fcvt.s.l", "rtz", s64)
DEF_FCVT_TO_S(op_fcvt_s_lu_rne, "fcvt.s.lu", "rne", u64)
DEF_FCVT_TO_S(op_fcvt_s_lu_rtz, "fcvt.s.lu", "rtz", u64)

static u64 make_pattern(u64 seed, int i) {
    u64 x = seed ^ (0x9e3779b97f4a7c15UL * (u64)(i + 1));
    return x ^ (x >> 17) ^ ((u64)i << 48);
}

static void fill_pattern(u64 seed) {
    for (int i = 0; i < 32; i = i + 1) {
        pattern[i] = make_pattern(seed, i);
        spattern[i] = (u32)make_pattern(seed ^ 0x55aa7711UL, i);
    }
}

static int raw_fp_state_ok(void) {
    u64 fcsr = store_fp_regs(snapshot);

    if (fcsr != 0x9f) {
        fprintf(2, "rvf_fp: raw fcsr got %p\n", fcsr);
        return 0;
    }
    for (int i = 0; i < 32; i = i + 1) {
        if (snapshot[i] != pattern[i]) {
            fprintf(2, "rvf_fp: raw f%d got %p expect %p\n", i, snapshot[i], pattern[i]);
            return 0;
        }
    }
    return 1;
}

static void run_rv32f_checks(int round) {
    u32 a = 0x3fc00000U;  /* 1.5 */
    u32 b = 0x40000000U;  /* 2.0 */
    u32 c = 0x3f400000U;  /* 0.75 */
    u32 n = 0xc0200000U;  /* -2.5 */

    clear_fcsr();
    check_u32(1, op_flw_fsw(spattern[round & 31]), spattern[round & 31]);
    check_u32(2, op_fmv_w_x(0x7fc12345U ^ (u32)round), 0x7fc12345U ^ (u32)round);

    check_u32(3, op_fadd_s(a, 0x40100000U), 0x40700000U);
    check_u32(4, op_fadd_s(n, 0x3f000000U), 0xc0000000U);
    check_u32(5, op_fsub_s(0x40700000U, a), 0x40100000U);
    check_u32(6, op_fsub_s(a, 0x40700000U), 0xc0100000U);
    check_u32(7, op_fmul_s(a, b), 0x40400000U);
    check_u32(8, op_fmul_s(n, 0x40800000U), 0xc1200000U);
    check_u32(9, op_fdiv_s(0x41100000U, 0x40100000U), 0x40800000U);
    check_u32(10, op_fdiv_s(0xc1100000U, 0x40400000U), 0xc0400000U);
    check_u32(11, op_fsqrt_s(0x41100000U), 0x40400000U);
    check_u32(12, op_fsqrt_s(0x41800000U), 0x40800000U);

    check_u32(13, op_fmadd_s(a, b, c), 0x40700000U);
    check_u32(14, op_fmsub_s(a, b, c), 0x40100000U);
    check_u32(15, op_fnmsub_s(a, b, c), 0xc0100000U);
    check_u32(16, op_fnmadd_s(a, b, c), 0xc0700000U);

    check_u32(17, op_fsgnj_s(a, n), 0xbfc00000U);
    check_u32(18, op_fsgnjn_s(a, n), 0x3fc00000U);
    check_u32(19, op_fsgnjx_s(a, n), 0xbfc00000U);
    check_u32(20, op_fmin_s(n, a), n);
    check_u32(21, op_fmax_s(n, a), a);

    check_u64(22, op_feq_s(a, a), 1);
    check_u64(23, op_feq_s(a, b), 0);
    check_u64(24, op_flt_s(a, b), 1);
    check_u64(25, op_flt_s(b, a), 0);
    check_u64(26, op_fle_s(a, a), 1);
    check_u64(27, op_fle_s(b, a), 0);

    check_u64(28, op_fclass_s(a), 0x40);
    check_u64(29, op_fclass_s(n), 0x02);
    check_u64(30, op_fclass_s(0x00000000U), 0x10);
    check_u64(31, op_fclass_s(0x80000000U), 0x08);
    check_u64(32, op_fclass_s(0x7f800000U), 0x80);
    check_u64(33, op_fclass_s(0x7fc00000U), 0x200);

    check_s64(34, op_fcvt_w_s_rtz(0x42f78000U), 123);
    check_s64(35, op_fcvt_w_s_rne(0x40600000U), 4);
    check_u64(36, op_fcvt_wu_s_rtz(0x42f78000U), 123);
    check_u64(37, op_fcvt_wu_s_rne(0x40600000U), 4);
    check_u32(38, op_fcvt_s_w_rne(-123), 0xc2f60000U);
    check_u32(39, op_fcvt_s_w_rtz(123456), 0x47f12000U);
    check_u32(40, op_fcvt_s_wu_rne(123456), 0x47f12000U);
    check_u32(41, op_fcvt_s_wu_rtz(0xffffffffUL), 0x4f7fffffU);
}

static void run_rv64f_checks(void) {
    check_s64(42, op_fcvt_l_s_rtz(0x53800000U), 1099511627776L);
    check_s64(43, op_fcvt_l_s_rne(0x40600000U), 4);
    check_u64(44, op_fcvt_lu_s_rtz(0x53800000U), 1099511627776UL);
    check_u64(45, op_fcvt_lu_s_rne(0x40600000U), 4);
    check_u32(46, op_fcvt_s_l_rne(-1099511627776L), 0xd3800000U);
    check_u32(47, op_fcvt_s_l_rtz(1099511627776L), 0x53800000U);
    check_u32(48, op_fcvt_s_lu_rne(1099511627776UL), 0x53800000U);
    check_u32(49, op_fcvt_s_lu_rtz(1099511627777UL), 0x53800000U);
}

static void run_single_instruction_tests(void) {
    for (int round = 0; round < RVF_ROUNDS; round = round + 1) {
        run_rv32f_checks(round);
        run_rv64f_checks();
    }
    if (failures != 0) {
        fail("rvf_fp", "single instruction checks");
    }
}

static void run_raw_preserve_test(void) {
    struct procinfo info;
    int status = 0;

    load_fp_regs(pattern);
    if (getprocinfo(&info) < 0 || !raw_fp_state_ok()) {
        fail("rvf_fp", "raw syscall preserve");
    }

    int pid = fork();
    if (pid < 0) {
        fail("rvf_fp", "raw fork");
    }
    if (pid == 0) {
        exit(raw_fp_state_ok() ? 0 : 1);
    }
    if (!raw_fp_state_ok()) {
        fail("rvf_fp", "raw parent fork preserve");
    }
    if (wait(&status) < 0 || status != 0) {
        fail("rvf_fp", "raw child fork preserve");
    }
}

int main(void) {
    fill_pattern(0x1020304050607080UL);
    run_single_instruction_tests();
    run_raw_preserve_test();
    pass("rvf_fp");
    return 0;
}
