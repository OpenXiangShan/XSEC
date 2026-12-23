#include "user.h"

struct test {
    const char* path;
    int expect_status;
};

static struct test tests[] = {
    {"/hello", 0},
    {"/fstest", 0},
    {"/fswritetest", 0},
    {"/fspersistcheck", 0},
    {"/cwdtest", 0},
    {"/createtest", 0},
    {"/fdtest", 0},
    {"/forktest", 0},
    {"/memtest", 0},
    {"/mmaptest", 0},
    {"/vmstress", 0},
    {"/proctest", 0},
    {"/intertest", 0},
    {"/pipetest", 0},
    {"/pipestress", 0},
    {"/pipemc", 0},
    {"/multicoretest", 0},
    {"/mcstress", 0},
    {"/proc_exec_chain", 77},
    {"/proc_exec_once", 91},
    {"/inter_exec_heap", 81},
    {"/inter_exec_stack", 82},
    {"/isatest/rvi_arith", 0},
    {"/isatest/rvi_loadstore", 0},
    {"/isatest/rva_sc", 0},
    {"/isatest/rva_stress", 0},
    {"/isatest/rvf_fp", 0},
    {"/isatest/rvd_fp", 0},
};

static const char* basename(const char* path) {
    const char* base = path;

    for (const char* p = path; *p != '\0'; p = p + 1) {
        if (*p == '/') {
            base = p + 1;
        }
    }
    return base;
}

static int run_one(struct test* t) {
    int status = -1;
    int pid;
    char* argv[2];

    printf("runall: RUN %s\n", t->path);
    pid = fork();
    if (pid < 0) {
        fprintf(2, "runall: FAIL: fork %s\n", t->path);
        return -1;
    }
    if (pid == 0) {
        argv[0] = (char*)basename(t->path);
        argv[1] = 0;
        execv(t->path, argv);
        fprintf(2, "runall: exec failed: %s\n", t->path);
        exit(127);
    }

    int got = wait(&status);
    if (got != pid) {
        fprintf(2, "runall: FAIL: wait %s got ", t->path);
        putint(got);
        fprintf(2, "\n");
        return -1;
    }
    if (status != t->expect_status) {
        fprintf(2, "runall: FAIL: %s status ", t->path);
        putint(status);
        fprintf(2, " expected ");
        putint(t->expect_status);
        fprintf(2, "\n");
        return -1;
    }

    printf("runall: OK %s\n", t->path);
    return 0;
}

int main(void) {
    int failures = 0;
    int n = (int)(sizeof(tests) / sizeof(tests[0]));

    for (int i = 0; i < n; i = i + 1) {
        if (run_one(&tests[i]) < 0) {
            failures = failures + 1;
        }
    }

    if (failures != 0) {
        fprintf(2, "runall: FAIL: ");
        putint(failures);
        fprintf(2, " failing tests\n");
        return 1;
    }
    pass("runall");
    return 0;
}
