// Minimal open file layer for minios syscalls.

#include "inc/file.h"
#include "inc/params.h"
#include "inc/platform.h"
#include "inc/pipe.h"
#include "inc/proc.h"
#include "inc/spinlock.h"
#include "inc/type.h"
#include "inc/vm.h"

struct {
    struct spinlock lock;
    struct file file[NFILE];
} ftable;

static struct spinlock console_lock;

static int consoleread(uint64 addr, int n) {
    struct proc* p = myproc();
    int total = 0;

    if (n < 0) {
        return -1;
    }

    while (total < n) {
        int c = platform_getchar();
        if (c < 0) {
            if (killed(p)) {
                return -1;
            }
            yield();
            continue;
        }

        if (c == '\r') {
            c = '\n';
        }

        if (c == 0x7f || c == '\b') {
            if (total > 0) {
                total = total - 1;
                platform_putchar('\b');
                platform_putchar(' ');
                platform_putchar('\b');
            }
            continue;
        }

        char ch = (char)c;
        if (copyout(p->pt, addr + (uint64)total, &ch, 1) < 0) {
            return -1;
        }
        total = total + 1;
        platform_putchar(ch);
        if (ch == '\n') {
            break;
        }
    }
    return total;
}

void fileinit(void) {
    spinlock_init(&ftable.lock, "file table");
    spinlock_init(&console_lock, "console write");
}

struct file* filealloc(void) {
    struct file* f;

    spinlock_acquire(&ftable.lock);
    for (f = ftable.file; f < &ftable.file[NFILE]; f = f + 1) {
        if (f->ref == 0) {
            f->type = FD_NONE;
            f->ref = 1;
            f->readable = 0;
            f->writable = 0;
            f->off = 0;
            f->major = 0;
            f->ip = NULL;
            f->pipe = NULL;
            spinlock_release(&ftable.lock);
            return f;
        }
    }
    spinlock_release(&ftable.lock);
    return NULL;
}

struct file* filedup(struct file* f) {
    if (f == NULL) {
        return NULL;
    }

    spinlock_acquire(&ftable.lock);
    if (f->ref < 1) {
        spinlock_release(&ftable.lock);
        panic("[file] dup");
    }
    f->ref = f->ref + 1;
    spinlock_release(&ftable.lock);
    return f;
}

void fileclose(struct file* f) {
    struct file ff;

    if (f == NULL) {
        return;
    }

    spinlock_acquire(&ftable.lock);
    if (f->ref < 1) {
        spinlock_release(&ftable.lock);
        panic("[file] close");
    }
    f->ref = f->ref - 1;
    if (f->ref > 0) {
        spinlock_release(&ftable.lock);
        return;
    }
    ff = *f;
    f->type = FD_NONE;
    f->readable = 0;
    f->writable = 0;
    f->off = 0;
    f->major = 0;
    f->ip = NULL;
    f->pipe = NULL;
    spinlock_release(&ftable.lock);

    if (ff.type == FD_INODE) {
        iput(ff.ip);
    } else if (ff.type == FD_PIPE) {
        pipeclose(ff.pipe, ff.writable);
    }
}

int fileread(struct file* f, uint64 addr, int n) {
    int r;
    struct proc* p = myproc();

    if (f == NULL || !f->readable || n < 0) {
        return -1;
    }

    if (f->type == FD_PIPE) {
        return piperead(f->pipe, addr, n);
    }

    if (f->type == FD_DEVICE && f->major == CONSOLE_DEV) {
        return consoleread(addr, n);
    }

    if (f->type == FD_INODE) {
        char buf[MINIOS_BSIZE];
        int total = 0;
        while (total < n) {
            int m = n - total;
            if (m > (int)sizeof(buf)) {
                m = sizeof(buf);
            }

            ilock(f->ip);
            r = readi(f->ip, buf, f->off, (uint)m);
            if (r > 0) {
                f->off = f->off + r;
            }
            iunlock(f->ip);

            if (r < 0) {
                return -1;
            }
            if (r == 0) {
                break;
            }
            if (copyout(p->pt, addr + total, buf, (uint64)r) < 0) {
                return -1;
            }
            total = total + r;
        }
        return total;
    }

    return -1;
}

int filewrite(struct file* f, uint64 addr, int n) {
    struct proc* p = myproc();

    if (f == NULL || !f->writable || n < 0) {
        return -1;
    }

    if (f->type == FD_PIPE) {
        return pipewrite(f->pipe, addr, n);
    }

    if (f->type == FD_DEVICE && (f->major == CONSOLE_DEV)) {
        char buf[MINIOS_BSIZE];
        int total = 0;
        while (total < n) {
            int m = n - total;
            if (m > (int)sizeof(buf)) {
                m = sizeof(buf);
            }
            if (copyin(p->pt, buf, addr + total, (uint64)m) < 0) {
                return -1;
            }
            spinlock_acquire(&console_lock);
            for (int i = 0; i < m; i = i + 1) {
                platform_putchar(buf[i]);
            }
            spinlock_release(&console_lock);
            total = total + m;
        }
        return total;
    }

    if (f->type == FD_INODE) {
        char buf[MINIOS_BSIZE];
        int total = 0;
        while (total < n) {
            int m = n - total;
            int r;
            if (m > (int)sizeof(buf)) {
                m = sizeof(buf);
            }
            if (copyin(p->pt, buf, addr + total, (uint64)m) < 0) {
                return -1;
            }

            ilock(f->ip);
            if (f->ip->type != MINIOS_T_FILE) {
                iunlock(f->ip);
                return -1;
            }
            r = writei(f->ip, buf, f->off, (uint)m);
            if (r > 0) {
                f->off = f->off + r;
            }
            iunlock(f->ip);

            if (r < 0) {
                return -1;
            }
            if (r == 0) {
                break;
            }
            total = total + r;
        }
        return total;
    }

    return -1;
}
