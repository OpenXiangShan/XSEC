#include "user.h"

#define MAXLINE 128
#define MAXARGS 16
#define MAXCMDS 8

struct cmd {
    char* argv[MAXARGS];
};

static int is_space(char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}

static void make_path(char* dst, const char* cmd) {
    if (cmd[0] == '/') {
        snprintf(dst, MAXLINE, "%s", cmd);
    } else if (cmd[0] == '.' && cmd[1] == '/') {
        snprintf(dst, MAXLINE, "%s", cmd);
    } else {
        snprintf(dst, MAXLINE, "/%s", cmd);
    }
}

static int read_line(char* line, int max) {
    int pos = 0;

    while (pos + 1 < max) {
        char c;
        int n = read(0, &c, 1);
        if (n <= 0) {
            return n;
        }
        if (c == '\n') {
            break;
        }
        line[pos] = c;
        pos = pos + 1;
    }
    line[pos] = '\0';
    return pos;
}

static int parse_line(char* line, struct cmd* cmds) {
    int ncmd = 0;
    int argc = 0;
    char* p = line;

    memset(cmds, 0, sizeof(struct cmd) * MAXCMDS);
    while (*p != '\0') {
        while (is_space(*p)) {
            *p = '\0';
            p++;
        }
        if (*p == '\0') {
            break;
        }
        if (*p == '|') {
            if (argc == 0 || ncmd + 1 >= MAXCMDS) {
                return -1;
            }
            cmds[ncmd].argv[argc] = 0;
            ncmd = ncmd + 1;
            argc = 0;
            *p = '\0';
            p++;
            continue;
        }
        if (argc + 1 >= MAXARGS) {
            return -1;
        }
        cmds[ncmd].argv[argc] = p;
        argc = argc + 1;
        while (*p != '\0' && !is_space(*p) && *p != '|') {
            p++;
        }
        if (*p == '|') {
            continue;
        }
        if (*p != '\0') {
            *p = '\0';
            p++;
        }
    }

    if (argc == 0) {
        return ncmd == 0 ? 0 : -1;
    }
    cmds[ncmd].argv[argc] = 0;
    return ncmd + 1;
}

static void run_child(struct cmd* cmd, int infd, int outfd) {
    char path[MAXLINE];

    if (infd >= 0) {
        close(0);
        if (dup(infd) != 0) {
            fprintf(2, "sh: dup stdin failed\n");
            exit(1);
        }
        close(infd);
    }
    if (outfd >= 0) {
        close(1);
        if (dup(outfd) != 1) {
            fprintf(2, "sh: dup stdout failed\n");
            exit(1);
        }
        close(outfd);
    }

    make_path(path, cmd->argv[0]);
    execv(path, cmd->argv);
    fprintf(2, "sh: exec failed: %s\n", cmd->argv[0]);
    exit(1);
}

static int run_pipeline(struct cmd* cmds, int ncmd) {
    int prev_read = -1;
    int pids[MAXCMDS];

    for (int i = 0; i < ncmd; i = i + 1) {
        int fds[2] = {-1, -1};
        int outfd = -1;

        if (i + 1 < ncmd) {
            if (pipe(fds) < 0) {
                fprintf(2, "sh: pipe failed\n");
                if (prev_read >= 0) {
                    close(prev_read);
                }
                return -1;
            }
            outfd = fds[1];
        }

        int pid = fork();
        if (pid < 0) {
            fprintf(2, "sh: fork failed\n");
            if (prev_read >= 0) {
                close(prev_read);
            }
            if (fds[0] >= 0) {
                close(fds[0]);
                close(fds[1]);
            }
            return -1;
        }
        if (pid == 0) {
            if (fds[0] >= 0) {
                close(fds[0]);
            }
            run_child(&cmds[i], prev_read, outfd);
        }

        pids[i] = pid;
        if (prev_read >= 0) {
            close(prev_read);
        }
        if (outfd >= 0) {
            close(outfd);
        }
        prev_read = fds[0];
    }
    if (prev_read >= 0) {
        close(prev_read);
    }

    int failed = 0;
    for (int i = 0; i < ncmd; i = i + 1) {
        int status = 0;
        int pid = wait(&status);
        if (pid < 0 || status != 0) {
            failed = 1;
        }
        (void)pids[i];
    }
    return failed ? -1 : 0;
}

int main(void) {
    char line[MAXLINE];
    struct cmd cmds[MAXCMDS];

    for (;;) {
        printf("$ ");
        int n = read_line(line, sizeof(line));
        if (n < 0) {
            fprintf(2, "sh: read failed\n");
            continue;
        }
        if (n == 0) {
            continue;
        }

        int ncmd = parse_line(line, cmds);
        if (ncmd < 0) {
            fprintf(2, "sh: syntax error\n");
            continue;
        }
        if (ncmd == 0) {
            continue;
        }
        if (strcmp(cmds[0].argv[0], "exit") == 0) {
            exit(0);
        }
        if (strcmp(cmds[0].argv[0], "cd") == 0) {
            if (ncmd != 1 || cmds[0].argv[1] == 0 || cmds[0].argv[2] != 0) {
                fprintf(2, "cd: usage: cd DIR\n");
                continue;
            }
            if (chdir(cmds[0].argv[1]) < 0) {
                fprintf(2, "cd: failed: %s\n", cmds[0].argv[1]);
            }
            continue;
        }
        if (strcmp(cmds[0].argv[0], "pwd") == 0) {
            char cwd[MAXLINE];
            if (ncmd != 1 || cmds[0].argv[1] != 0) {
                fprintf(2, "pwd: usage: pwd\n");
                continue;
            }
            if (getcwd(cwd, sizeof(cwd)) < 0) {
                fprintf(2, "pwd: failed\n");
                continue;
            }
            printf("%s\n", cwd);
            continue;
        }
        run_pipeline(cmds, ncmd);
    }
}
