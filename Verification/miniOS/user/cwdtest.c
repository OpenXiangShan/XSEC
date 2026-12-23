#include "user.h"

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("cwdtest", msg);
    }
}

int main(void) {
    char buf[64];
    int pid;
    int status = 0;

    expect(chdir("/fsfiles/nested") == 0, "chdir nested");
    expect(getcwd(buf, sizeof(buf)) == 0, "parent getcwd");
    expect(strcmp(buf, "/fsfiles/nested") == 0, "parent cwd");

    pid = fork();
    expect(pid >= 0, "fork");
    if (pid == 0) {
        char* argv[] = {"cwd_exec_check", 0};
        execv("/cwd_exec_check", argv);
        fail("cwdtest", "exec cwd_exec_check");
    }
    expect(wait(&status) == pid, "wait exec child");
    expect(status == 0, "exec child status");

    pid = fork();
    expect(pid >= 0, "fork chdir child");
    if (pid == 0) {
        expect(chdir("/") == 0, "child chdir root");
        expect(getcwd(buf, sizeof(buf)) == 0, "child getcwd");
        expect(strcmp(buf, "/") == 0, "child cwd root");
        exit(0);
    }
    expect(wait(&status) == pid, "wait chdir child");
    expect(status == 0, "chdir child status");
    expect(getcwd(buf, sizeof(buf)) == 0, "parent getcwd after child");
    expect(strcmp(buf, "/fsfiles/nested") == 0, "parent cwd unchanged");

    pass("cwdtest");
    return 0;
}
