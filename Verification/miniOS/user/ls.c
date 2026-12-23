#include "user.h"

#define COLOR_EXEC "\033[32m"
#define COLOR_DIR  "\033[34m"
#define COLOR_RESET "\033[0m"

static const char* exec_names[] = {
    "init",
    "sh",
    "ls",
    "cat",
    "wc",
    "hello",
    "runall",
    "fstest",
    "fswritetest",
    "fspersistcheck",
    "cwdtest",
    "cwd_exec_check",
    "createtest",
    "fdtest",
    "forktest",
    "memtest",
    "mmaptest",
    "vmstress",
    "proctest",
    "intertest",
    "pipetest",
    "pipestress",
    "pipemc",
    "multicoretest",
    "multicore_chil",
    "mcstress",
    "mcstress_child",
    "child",
    "proc_exec_ok",
    "proc_exec_chai",
    "proc_exec_fail",
    "proc_exec_once",
    "inter_exec_hea",
    "inter_exec_sta",
    "inter_exec_fai",
    "rvi_arith",
    "rvi_loadstore",
    "rva_sc",
    "rva_stress",
    "rvf_fp",
    "rvd_fp",
    0,
};

static int dirent_name_eq(char name[MINIOS_DIRSIZ], const char* s) {
    int i;

    for (i = 0; i < MINIOS_DIRSIZ; i = i + 1) {
        char c = name[i];
        if (c == '\0' || s[i] == '\0') {
            return c == '\0' && s[i] == '\0';
        }
        if (c != s[i]) {
            return 0;
        }
    }
    return s[i] == '\0';
}

static int is_exec_name(char name[MINIOS_DIRSIZ]) {
    for (int i = 0; exec_names[i] != 0; i = i + 1) {
        if (dirent_name_eq(name, exec_names[i])) {
            return 1;
        }
    }
    return 0;
}

static int is_dir(char name[MINIOS_DIRSIZ]) {
    struct dirent scratch[1];
    char path[MINIOS_DIRSIZ + 1];
    int i;

    for (i = 0; i < MINIOS_DIRSIZ && name[i] != '\0'; i = i + 1) {
        path[i] = name[i];
    }
    path[i] = '\0';
    return getdents(path, scratch, 1) >= 0;
}

static void print_name(char name[MINIOS_DIRSIZ], const char* color) {
    if (color != 0) {
        puts(color);
    }
    for (int i = 0; i < MINIOS_DIRSIZ && name[i] != '\0'; i = i + 1) {
        write(1, &name[i], 1);
    }
    if (color != 0) {
        puts(COLOR_RESET);
    }
    write(1, "\n", 1);
}

int main(void) {
    struct dirent entries[64];
    int n = getdents(".", entries, 64);

    if (n < 0) {
        fprintf(2, "ls: getdents failed\n");
        exit(1);
    }

    for (int i = 0; i < n; i = i + 1) {
        if (entries[i].inum == 0) {
            continue;
        }
        if (is_dir(entries[i].name)) {
            print_name(entries[i].name, COLOR_DIR);
        } else if (is_exec_name(entries[i].name)) {
            print_name(entries[i].name, COLOR_EXEC);
        } else {
            print_name(entries[i].name, 0);
        }
    }
    exit(0);
}
