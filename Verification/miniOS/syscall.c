// System call argument validation and dispatch.

#include "inc/syscall.h"
#include "inc/file.h"
#include "inc/fs.h"
#include "inc/params.h"
#include "inc/pipe.h"
#include "inc/proc.h"
#include "inc/riscv.h"
#include "inc/type.h"
#include "inc/vm.h"

#define MAXPATH 128
#define MAXARG 16
#define MAX_DIRENTS 64

static uint64 argraw(int n) {
    struct proc* p = myproc();
    switch (n) {
    case 0:
        return p->tf->a0;
    case 1:
        return p->tf->a1;
    case 2:
        return p->tf->a2;
    case 3:
        return p->tf->a3;
    case 4:
        return p->tf->a4;
    case 5:
        return p->tf->a5;
    default:
        panic("[syscall] argraw");
    }
    return 0;
}

static int argint(int n, int* ip) {
    *ip = (int)argraw(n);
    return 0;
}

static int argaddr(int n, uint64* ip) {
    *ip = argraw(n);
    if (*ip >= MAXVA) {
        return -1;
    }
    return 0;
}

static int argstr(int n, char* buf, int max) {
    uint64 addr;
    if (argaddr(n, &addr) < 0) {
        return -1;
    }
    if (copyinstr(myproc()->pt, buf, addr, (uint64)max) < 0) {
        return -1;
    }
    return 0;
}

static struct file* argfd(int n, int* pfd) {
    int fd;
    struct file* f;
    struct proc* p = myproc();

    if (argint(n, &fd) < 0) {
        return NULL;
    }
    if (fd < 0 || fd >= NOFILE || (f = p->proc_ftab[fd]) == NULL) {
        return NULL;
    }
    if (pfd) {
        *pfd = fd;
    }
    return f;
}

static int fdalloc(struct file* f) {
    struct proc* p = myproc();

    for (int fd = 0; fd < NOFILE; fd = fd + 1) {
        if (p->proc_ftab[fd] == NULL) {
            p->proc_ftab[fd] = f;
            return fd;
        }
    }
    return -1;
}

static uint64 sys_fork(void) {
    return (uint64)kfork();
}

static uint64 sys_exit(void) {
    int status;

    if (argint(0, &status) < 0) {
        return -1;
    }
    kexit(status);
    return 0;
}

static uint64 sys_wait(void) {
    uint64 addr;

    if (argaddr(0, &addr) < 0 && argraw(0) != 0) {
        return -1;
    }
    return (uint64)kwait(argraw(0) == 0 ? 0 : addr);
}

static uint64 sys_exec(void) {
    char path[MAXPATH];
    int ret;

    if (argstr(0, path, sizeof(path)) < 0) {
        return -1;
    }
    ret = kexec(path);
    return ret < 0 ? (uint64)-1 : 1;
}

static uint64 sys_execv(void) {
    char path[MAXPATH];
    char argv[MAXARG][MAXPATH];
    uint64 argvaddr;
    int argc = 0;

    if (argstr(0, path, sizeof(path)) < 0 || argaddr(1, &argvaddr) < 0) {
        return -1;
    }
    if (argvaddr == 0) {
        return (uint64)kexec(path);
    }

    for (;;) {
        uint64 uarg;

        if (argc >= MAXARG) {
            return -1;
        }
        if (copyin(myproc()->pt, (char*)&uarg, argvaddr + (uint64)argc * sizeof(uint64),
                   sizeof(uint64)) < 0) {
            return -1;
        }
        if (uarg == 0) {
            break;
        }
        if (uarg >= MAXVA || copyinstr(myproc()->pt, argv[argc], uarg, sizeof(argv[argc])) < 0) {
            return -1;
        }
        argc = argc + 1;
    }

    int ret = kexecv(path, argv, argc);
    if (ret < 0) {
        return (uint64)-1;
    }
    return (uint64)(argc == 0 ? 1 : argc);
}

static uint64 sys_kill(void) {
    int pid;

    if (argint(0, &pid) < 0) {
        return -1;
    }
    return (uint64)kkill(pid);
}

static uint64 sys_sbrk(void) {
    int n;

    if (argint(0, &n) < 0) {
        return (uint64)-1;
    }
    return growproc(n);
}

static uint64 sys_read(void) {
    struct file* f;
    int n;
    uint64 addr;

    if ((f = argfd(0, NULL)) == NULL || argaddr(1, &addr) < 0 || argint(2, &n) < 0) {
        return -1;
    }
    return (uint64)fileread(f, addr, n);
}

static uint64 sys_write(void) {
    struct file* f;
    int n;
    uint64 addr;

    if ((f = argfd(0, NULL)) == NULL || argaddr(1, &addr) < 0 || argint(2, &n) < 0) {
        return -1;
    }
    return (uint64)filewrite(f, addr, n);
}

static uint64 sys_open(void) {
    char path[MAXPATH];
    int flags;
    int mode;
    struct inode* ip;
    struct file* f;
    int fd;

    if (argstr(0, path, sizeof(path)) < 0 || argint(1, &flags) < 0) {
        return -1;
    }

    mode = flags & ~O_CREATE;
    if (mode != O_RDONLY && mode != O_WRONLY && mode != O_RDWR) {
        return -1;
    }

    if (flags & O_CREATE) {
        ip = fs_create(myproc()->cwd, path);
    } else {
        ip = namei_at(myproc()->cwd, path);
    }
    if (ip == NULL) {
        return -1;
    }

    ilock(ip);
    if (ip->type != MINIOS_T_FILE) {
        iunlock(ip);
        iput(ip);
        return -1;
    }
    iunlock(ip);

    f = filealloc();
    if (f == NULL || (fd = fdalloc(f)) < 0) {
        if (f) {
            fileclose(f);
        }
        iput(ip);
        return -1;
    }

    f->type = FD_INODE;
    f->readable = (mode == O_RDONLY || mode == O_RDWR);
    f->writable = (mode == O_WRONLY || mode == O_RDWR);
    f->off = 0;
    f->ip = ip;
    return fd;
}

static uint64 sys_unlink(void) {
    char path[MAXPATH];

    if (argstr(0, path, sizeof(path)) < 0) {
        return -1;
    }
    return (uint64)fs_unlink(myproc()->cwd, path);
}

static uint64 sys_close(void) {
    int fd;
    struct file* f;
    struct proc* p = myproc();

    if ((f = argfd(0, &fd)) == NULL) {
        return -1;
    }
    p->proc_ftab[fd] = NULL;
    fileclose(f);
    return 0;
}

static uint64 sys_dup(void) {
    struct file* f;
    int fd;

    if ((f = argfd(0, NULL)) == NULL) {
        return -1;
    }
    if ((fd = fdalloc(f)) < 0) {
        return -1;
    }
    filedup(f);
    return fd;
}

static uint64 sys_pipe(void) {
    uint64 addr;
    struct file* rf;
    struct file* wf;
    int fd0;
    int fd1;
    int fds[2];
    struct proc* p = myproc();

    if (argaddr(0, &addr) < 0) {
        return -1;
    }
    if (pipealloc(&rf, &wf) < 0) {
        return -1;
    }

    fd0 = fdalloc(rf);
    if (fd0 < 0) {
        fileclose(rf);
        fileclose(wf);
        return -1;
    }
    fd1 = fdalloc(wf);
    if (fd1 < 0) {
        p->proc_ftab[fd0] = NULL;
        fileclose(rf);
        fileclose(wf);
        return -1;
    }

    fds[0] = fd0;
    fds[1] = fd1;
    if (copyout(p->pt, addr, (char*)fds, sizeof(fds)) < 0) {
        p->proc_ftab[fd0] = NULL;
        p->proc_ftab[fd1] = NULL;
        fileclose(rf);
        fileclose(wf);
        return -1;
    }
    return 0;
}

static uint64 sys_getdents(void) {
    char path[MAXPATH];
    uint64 addr;
    int max;
    int n;
    struct dirent entries[MAX_DIRENTS];

    if (argstr(0, path, sizeof(path)) < 0 || argaddr(1, &addr) < 0 || argint(2, &max) < 0) {
        return -1;
    }
    if (max < 0) {
        return -1;
    }
    if (max > MAX_DIRENTS) {
        max = MAX_DIRENTS;
    }

    n = fs_getdents(myproc()->cwd, path, entries, max);
    if (n < 0) {
        return -1;
    }
    if (copyout(myproc()->pt, addr, (char*)entries, (uint64)(n * (int)sizeof(struct dirent))) < 0) {
        return -1;
    }
    return (uint64)n;
}

static uint64 sys_chdir(void) {
    char path[MAXPATH];
    struct inode* ip;
    struct proc* p = myproc();

    if (argstr(0, path, sizeof(path)) < 0) {
        return -1;
    }

    ip = namei_at(p->cwd, path);
    if (ip == NULL) {
        return -1;
    }
    ilock(ip);
    if (ip->type != MINIOS_T_DIR) {
        iunlock(ip);
        iput(ip);
        return -1;
    }
    iunlock(ip);

    proc_chcwd(p, ip);
    return 0;
}

static uint64 sys_getcwd(void) {
    char path[MAXPATH];
    uint64 addr;
    int max;

    if (argaddr(0, &addr) < 0 || argint(1, &max) < 0 || max <= 0 || max > MAXPATH) {
        return -1;
    }
    if (fs_getcwd(myproc()->cwd, path, max) < 0) {
        return -1;
    }
    if (copyout(myproc()->pt, addr, path, (uint64)max) < 0) {
        return -1;
    }
    return 0;
}

static uint64 sys_getprocinfo(void) {
    uint64 addr;
    struct proc* p = myproc();
    struct procinfo info;

    if (argaddr(0, &addr) < 0) {
        return (uint64)-1;
    }

    info.pid = p->pid;
    info.cpu_id = (int)p->tf->kernel_hartid;
    info.state = p->state;
    info.killed = p->killed;
    info.heap_start = p->heap_start;
    info.heap_size = p->heap_size;
    info.stack_base = p->stack_base;
    info.stack_top = p->stack_top;
    info.vm_size = p->vm_size;
    info.open_files = 0;
    for (int fd = 0; fd < NOFILE; fd = fd + 1) {
        if (p->proc_ftab[fd] != NULL) {
            info.open_files = info.open_files + 1;
        }
    }

    if (copyout(p->pt, addr, (char*)&info, sizeof(info)) < 0) {
        return (uint64)-1;
    }
    return 0;
}

static uint64 sys_mmap(void) {
    uint64 addr;
    uint64 length;
    uint64 offset;
    int prot;
    int flags;
    int fd;

    if (argaddr(0, &addr) < 0 || argaddr(1, &length) < 0 || argint(2, &prot) < 0 ||
        argint(3, &flags) < 0 || argint(4, &fd) < 0 || argaddr(5, &offset) < 0) {
        return (uint64)-1;
    }
    return kmmap(addr, length, prot, flags, fd, offset);
}

static uint64 sys_munmap(void) {
    uint64 addr;
    uint64 length;

    if (argaddr(0, &addr) < 0 || argaddr(1, &length) < 0) {
        return (uint64)-1;
    }
    return (uint64)kmunmap(addr, length);
}

static uint64 (*syscalls[])(void) = {
    [SYS_fork] sys_fork,
    [SYS_exit] sys_exit,
    [SYS_wait] sys_wait,
    [SYS_exec] sys_exec,
    [SYS_execv] sys_execv,
    [SYS_read] sys_read,
    [SYS_kill] sys_kill,
    [SYS_sbrk] sys_sbrk,
    [SYS_open] sys_open,
    [SYS_write] sys_write,
    [SYS_close] sys_close,
    [SYS_dup] sys_dup,
    [SYS_pipe] sys_pipe,
    [SYS_getdents] sys_getdents,
    [SYS_chdir] sys_chdir,
    [SYS_getcwd] sys_getcwd,
    [SYS_unlink] sys_unlink,
    [SYS_mmap] sys_mmap,
    [SYS_munmap] sys_munmap,
    [SYS_getprocinfo] sys_getprocinfo,
};

void syscall(void) {
    int num;
    struct proc* p = myproc();

    num = p->tf->a7;
    if (num > 0 && num < (int)(sizeof(syscalls) / sizeof(syscalls[0])) && syscalls[num]) {
        p->tf->a0 = syscalls[num]();
    } else {
        p->tf->a0 = (uint64)-1;
    }
}
