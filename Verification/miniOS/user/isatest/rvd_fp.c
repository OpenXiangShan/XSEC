#include "../user.h"

typedef unsigned int u32;
typedef unsigned long u64;
typedef long s64;

#define RVD_ROUNDS 512

static int failures;
static u64 pattern[32];
static u64 snapshot[32];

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
            fprintf(2, "rvd_fp: check %d got %p expect %p\n", id, got, expect);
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

#define DEF_BIN_D(fn, insn) \
static u64 fn(u64 a, u64 b) { \
    u64 r; \
    asm volatile("fmv.d.x f0, %1\n" \
                 "fmv.d.x f1, %2\n" \
                 insn " f2, f0, f1, rne\n" \
                 "fmv.x.d %0, f2\n" \
                 : "=r"(r) \
                 : "r"(a), "r"(b) \
                 : "f0", "f1", "f2", "memory"); \
    return r; \
}

DEF_BIN_D(op_fadd_d, "fadd.d")
DEF_BIN_D(op_fsub_d, "fsub.d")
DEF_BIN_D(op_fmul_d, "fmul.d")
DEF_BIN_D(op_fdiv_d, "fdiv.d")

#define DEF_FMA_D(fn, insn) \
static u64 fn(u64 a, u64 b, u64 c) { \
    u64 r; \
    asm volatile("fmv.d.x f0, %1\n" \
                 "fmv.d.x f1, %2\n" \
                 "fmv.d.x f2, %3\n" \
                 insn " f3, f0, f1, f2, rne\n" \
                 "fmv.x.d %0, f3\n" \
                 : "=r"(r) \
                 : "r"(a), "r"(b), "r"(c) \
                 : "f0", "f1", "f2", "f3", "memory"); \
    return r; \
}

DEF_FMA_D(op_fmadd_d, "fmadd.d")
DEF_FMA_D(op_fmsub_d, "fmsub.d")
DEF_FMA_D(op_fnmsub_d, "fnmsub.d")
DEF_FMA_D(op_fnmadd_d, "fnmadd.d")

static u64 op_fsqrt_d(u64 a) {
    u64 r;
    asm volatile("fmv.d.x f0, %1\n"
                 "fsqrt.d f1, f0, rne\n"
                 "fmv.x.d %0, f1\n"
                 : "=r"(r)
                 : "r"(a)
                 : "f0", "f1", "memory");
    return r;
}

#define DEF_SIGN_D(fn, insn) \
static u64 fn(u64 a, u64 b) { \
    u64 r; \
    asm volatile("fmv.d.x f0, %1\n" \
                 "fmv.d.x f1, %2\n" \
                 insn " f2, f0, f1\n" \
                 "fmv.x.d %0, f2\n" \
                 : "=r"(r) \
                 : "r"(a), "r"(b) \
                 : "f0", "f1", "f2", "memory"); \
    return r; \
}

DEF_SIGN_D(op_fsgnj_d, "fsgnj.d")
DEF_SIGN_D(op_fsgnjn_d, "fsgnjn.d")
DEF_SIGN_D(op_fsgnjx_d, "fsgnjx.d")
DEF_SIGN_D(op_fmin_d, "fmin.d")
DEF_SIGN_D(op_fmax_d, "fmax.d")

static u64 op_fld_fsd(u64 a) {
    u64 in = a;
    u64 out = 0;
    asm volatile("fld f0, 0(%1)\n"
                 "fsd f0, 0(%2)\n"
                 : "=m"(out)
                 : "r"(&in), "r"(&out), "m"(in)
                 : "f0", "memory");
    return out;
}

static u64 op_fmv_d_x(u64 a) {
    u64 r;
    asm volatile("fmv.d.x f0, %1\n"
                 "fmv.x.d %0, f0\n"
                 : "=r"(r)
                 : "r"(a)
                 : "f0", "memory");
    return r;
}

#define DEF_CMP_D(fn, insn) \
static u64 fn(u64 a, u64 b) { \
    u64 r; \
    asm volatile("fmv.d.x f0, %1\n" \
                 "fmv.d.x f1, %2\n" \
                 insn " %0, f0, f1\n" \
                 : "=r"(r) \
                 : "r"(a), "r"(b) \
                 : "f0", "f1", "memory"); \
    return r; \
}

DEF_CMP_D(op_feq_d, "feq.d")
DEF_CMP_D(op_flt_d, "flt.d")
DEF_CMP_D(op_fle_d, "fle.d")

static u64 op_fclass_d(u64 a) {
    u64 r;
    asm volatile("fmv.d.x f0, %1\n"
                 "fclass.d %0, f0\n"
                 : "=r"(r)
                 : "r"(a)
                 : "f0", "memory");
    return r;
}

#define DEF_FCVT_FROM_D(fn, insn, rm, type) \
static type fn(u64 a) { \
    type r; \
    asm volatile("fmv.d.x f0, %1\n" \
                 insn " %0, f0, " rm "\n" \
                 : "=r"(r) \
                 : "r"(a) \
                 : "f0", "memory"); \
    return r; \
}

DEF_FCVT_FROM_D(op_fcvt_w_d_rtz, "fcvt.w.d", "rtz", s64)
DEF_FCVT_FROM_D(op_fcvt_w_d_rne, "fcvt.w.d", "rne", s64)
DEF_FCVT_FROM_D(op_fcvt_wu_d_rtz, "fcvt.wu.d", "rtz", u64)
DEF_FCVT_FROM_D(op_fcvt_wu_d_rne, "fcvt.wu.d", "rne", u64)
DEF_FCVT_FROM_D(op_fcvt_l_d_rtz, "fcvt.l.d", "rtz", s64)
DEF_FCVT_FROM_D(op_fcvt_l_d_rne, "fcvt.l.d", "rne", s64)
DEF_FCVT_FROM_D(op_fcvt_lu_d_rtz, "fcvt.lu.d", "rtz", u64)
DEF_FCVT_FROM_D(op_fcvt_lu_d_rne, "fcvt.lu.d", "rne", u64)

#define DEF_FCVT_TO_D(fn, insn, type) \
static u64 fn(type a) { \
    u64 r; \
    asm volatile(insn " f0, %1\n" \
                 "fmv.x.d %0, f0\n" \
                 : "=r"(r) \
                 : "r"(a) \
                 : "f0", "memory"); \
    return r; \
}

DEF_FCVT_TO_D(op_fcvt_d_w, "fcvt.d.w", s64)
DEF_FCVT_TO_D(op_fcvt_d_wu, "fcvt.d.wu", u64)
DEF_FCVT_TO_D(op_fcvt_d_l, "fcvt.d.l", s64)
DEF_FCVT_TO_D(op_fcvt_d_lu, "fcvt.d.lu", u64)

static u64 op_fcvt_d_s(u32 a) {
    u64 r;
    asm volatile("fmv.w.x f0, %1\n"
                 "fcvt.d.s f1, f0\n"
                 "fmv.x.d %0, f1\n"
                 : "=r"(r)
                 : "r"((u64)a)
                 : "f0", "f1", "memory");
    return r;
}

static u32 op_fcvt_s_d(u64 a) {
    u64 r;
    asm volatile("fmv.d.x f0, %1\n"
                 "fcvt.s.d f1, f0, rne\n"
                 "fmv.x.w %0, f1\n"
                 : "=r"(r)
                 : "r"(a)
                 : "f0", "f1", "memory");
    return low32(r);
}

static u64 make_pattern(u64 seed, int i) {
    u64 x = seed ^ (0x9e3779b97f4a7c15UL * (u64)(i + 1));
    return x ^ (x >> 17) ^ ((u64)i << 48);
}

static void fill_pattern(u64 seed) {
    for (int i = 0; i < 32; i = i + 1) {
        pattern[i] = make_pattern(seed, i);
    }
}

static int raw_fp_state_ok(void) {
    u64 fcsr = store_fp_regs(snapshot);

    if (fcsr != 0x9f) {
        fprintf(2, "rvd_fp: raw fcsr got %p\n", fcsr);
        return 0;
    }
    for (int i = 0; i < 32; i = i + 1) {
        if (snapshot[i] != pattern[i]) {
            fprintf(2, "rvd_fp: raw f%d got %p expect %p\n", i, snapshot[i], pattern[i]);
            return 0;
        }
    }
    return 1;
}

static void run_rv32d_checks(int round) {
    u64 a = 0x3ff8000000000000UL;  /* 1.5 */
    u64 b = 0x4000000000000000UL;  /* 2.0 */
    u64 c = 0x3fe8000000000000UL;  /* 0.75 */
    u64 n = 0xc004000000000000UL;  /* -2.5 */

    clear_fcsr();
    check_u64(1, op_fld_fsd(pattern[round & 31]), pattern[round & 31]);
    check_u64(2, op_fmv_d_x(0x7ff8123456789abcUL ^ (u64)round), 0x7ff8123456789abcUL ^ (u64)round);
    check_u64(3, op_fadd_d(a, 0x4002000000000000UL), 0x400e000000000000UL);
    check_u64(4, op_fadd_d(n, 0x3fe0000000000000UL), 0xc000000000000000UL);
    check_u64(5, op_fsub_d(0x400e000000000000UL, a), 0x4002000000000000UL);
    check_u64(6, op_fsub_d(a, 0x400e000000000000UL), 0xc002000000000000UL);
    check_u64(7, op_fmul_d(a, b), 0x4008000000000000UL);
    check_u64(8, op_fmul_d(n, 0x4010000000000000UL), 0xc024000000000000UL);
    check_u64(9, op_fdiv_d(0x4022000000000000UL, 0x4002000000000000UL), 0x4010000000000000UL);
    check_u64(10, op_fdiv_d(0xc022000000000000UL, 0x4008000000000000UL), 0xc008000000000000UL);
    check_u64(11, op_fsqrt_d(0x4022000000000000UL), 0x4008000000000000UL);
    check_u64(12, op_fsqrt_d(0x4030000000000000UL), 0x4010000000000000UL);
    check_u64(13, op_fmadd_d(a, b, c), 0x400e000000000000UL);
    check_u64(14, op_fmsub_d(a, b, c), 0x4002000000000000UL);
    check_u64(15, op_fnmsub_d(a, b, c), 0xc002000000000000UL);
    check_u64(16, op_fnmadd_d(a, b, c), 0xc00e000000000000UL);
    check_u64(17, op_fsgnj_d(a, n), 0xbff8000000000000UL);
    check_u64(18, op_fsgnjn_d(a, n), a);
    check_u64(19, op_fsgnjx_d(a, n), 0xbff8000000000000UL);
    check_u64(20, op_fmin_d(n, a), n);
    check_u64(21, op_fmax_d(n, a), a);
    check_u64(22, op_feq_d(a, a), 1);
    check_u64(23, op_feq_d(a, b), 0);
    check_u64(24, op_flt_d(a, b), 1);
    check_u64(25, op_flt_d(b, a), 0);
    check_u64(26, op_fle_d(a, a), 1);
    check_u64(27, op_fle_d(b, a), 0);
    check_u64(28, op_fclass_d(a), 0x40);
    check_u64(29, op_fclass_d(n), 0x02);
    check_u64(30, op_fclass_d(0x0000000000000000UL), 0x10);
    check_u64(31, op_fclass_d(0x8000000000000000UL), 0x08);
    check_u64(32, op_fclass_d(0x7ff0000000000000UL), 0x80);
    check_u64(33, op_fclass_d(0x7ff8000000000000UL), 0x200);
    check_s64(34, op_fcvt_w_d_rtz(0x405ef00000000000UL), 123);
    check_s64(35, op_fcvt_w_d_rne(0x400c000000000000UL), 4);
    check_u64(36, op_fcvt_wu_d_rtz(0x405ef00000000000UL), 123);
    check_u64(37, op_fcvt_wu_d_rne(0x400c000000000000UL), 4);
    check_u64(38, op_fcvt_d_w(-123), 0xc05ec00000000000UL);
    check_u64(39, op_fcvt_d_wu(123456), 0x40fe240000000000UL);
    check_u64(40, op_fcvt_d_s(0x3fc00000U), a);
    check_u32(41, op_fcvt_s_d(a), 0x3fc00000U);
}

static void run_rv64d_checks(void) {
    check_s64(42, op_fcvt_l_d_rtz(0x4270000000000000UL), 1099511627776L);
    check_s64(43, op_fcvt_l_d_rne(0x400c000000000000UL), 4);
    check_u64(44, op_fcvt_lu_d_rtz(0x4270000000000000UL), 1099511627776UL);
    check_u64(45, op_fcvt_lu_d_rne(0x400c000000000000UL), 4);
    check_u64(46, op_fcvt_d_l(-1099511627776L), 0xc270000000000000UL);
    check_u64(47, op_fcvt_d_lu(1099511627776UL), 0x4270000000000000UL);
}

static void run_double_instruction_tests(void) {
    for (int round = 0; round < RVD_ROUNDS; round = round + 1) {
        run_rv32d_checks(round);
        run_rv64d_checks();
    }
    if (failures != 0) {
        fail("rvd_fp", "double instruction checks");
    }
}

static void run_raw_preserve_test(void) {
    struct procinfo info;
    int status = 0;

    load_fp_regs(pattern);
    if (getprocinfo(&info) < 0 || !raw_fp_state_ok()) {
        fail("rvd_fp", "raw syscall preserve");
    }

    int pid = fork();
    if (pid < 0) {
        fail("rvd_fp", "raw fork");
    }
    if (pid == 0) {
        exit(raw_fp_state_ok() ? 0 : 1);
    }
    if (!raw_fp_state_ok()) {
        fail("rvd_fp", "raw parent fork preserve");
    }
    if (wait(&status) < 0 || status != 0) {
        fail("rvd_fp", "raw child fork preserve");
    }
}

int main(void) {
    fill_pattern(0x8070605040302010UL);
    run_double_instruction_tests();
    run_raw_preserve_test();
    pass("rvd_fp");
    return 0;
}
