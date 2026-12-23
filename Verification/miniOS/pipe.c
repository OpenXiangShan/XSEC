#include "inc/file.h"
#include "inc/kalloc.h"
#include "inc/pipe.h"
#include "inc/proc.h"
#include "inc/riscv.h"
#include "inc/spinlock.h"
#include "inc/type.h"
#include "inc/vm.h"

struct pipe {
    struct spinlock lock;
    uint readopen;
    uint writeopen;
    uint nread;
    uint nwrite;
    uint cap;
};

static struct pipe* page_to_pipe(void* page) {
    return (struct pipe*)((uint64)page + PGSIZE - sizeof(struct pipe));
}

static void* pipe_page(struct pipe* pi) {
    return (void*)PGROUNDDOWN((uint64)pi);
}

static uchar* pipe_data(struct pipe* pi) {
    return (uchar*)pipe_page(pi);
}

int pipealloc(struct file** rf, struct file** wf) {
    void* page;
    struct pipe* pi;

    *rf = NULL;
    *wf = NULL;

    page = kalloc();
    if (page == NULL) {
        return -1;
    }
    pi = page_to_pipe(page);
    spinlock_init(&pi->lock, "pipe");
    pi->readopen = 1;
    pi->writeopen = 1;
    pi->nread = 0;
    pi->nwrite = 0;
    pi->cap = PGSIZE - sizeof(*pi);

    *rf = filealloc();
    *wf = filealloc();
    if (*rf == NULL || *wf == NULL) {
        if (*rf) {
            fileclose(*rf);
            *rf = NULL;
        }
        if (*wf) {
            fileclose(*wf);
            *wf = NULL;
        }
        kfree(page);
        return -1;
    }

    (*rf)->type = FD_PIPE;
    (*rf)->readable = 1;
    (*rf)->writable = 0;
    (*rf)->pipe = pi;

    (*wf)->type = FD_PIPE;
    (*wf)->readable = 0;
    (*wf)->writable = 1;
    (*wf)->pipe = pi;
    return 0;
}

void pipeclose(struct pipe* pi, int writable) {
    int dofree = 0;

    spinlock_acquire(&pi->lock);
    if (writable) {
        pi->writeopen = 0;
        wakeup(&pi->nread);
    } else {
        pi->readopen = 0;
        wakeup(&pi->nwrite);
    }
    if (!pi->readopen && !pi->writeopen) {
        dofree = 1;
    }
    spinlock_release(&pi->lock);

    if (dofree) {
        kfree(pipe_page(pi));
    }
}

int piperead(struct pipe* pi, uint64 addr, int n) {
    struct proc* p = myproc();
    int i;

    if (n < 0) {
        return -1;
    }

    spinlock_acquire(&pi->lock);
    while (pi->nread == pi->nwrite && pi->writeopen) {
        if (killed(p)) {
            spinlock_release(&pi->lock);
            return -1;
        }
        sleep(&pi->nread, &pi->lock);
    }

    for (i = 0; i < n && pi->nread != pi->nwrite; i = i + 1) {
        uchar ch = pipe_data(pi)[pi->nread % pi->cap];
        pi->nread = pi->nread + 1;
        if (copyout(p->pt, addr + (uint64)i, (char*)&ch, 1) < 0) {
            spinlock_release(&pi->lock);
            return -1;
        }
    }
    wakeup(&pi->nwrite);
    spinlock_release(&pi->lock);
    return i;
}

int pipewrite(struct pipe* pi, uint64 addr, int n) {
    struct proc* p = myproc();
    int i;

    if (n < 0) {
        return -1;
    }

    spinlock_acquire(&pi->lock);
    for (i = 0; i < n; i = i + 1) {
        uchar ch;

        while (pi->nwrite == pi->nread + pi->cap) {
            if (!pi->readopen || killed(p)) {
                spinlock_release(&pi->lock);
                return -1;
            }
            wakeup(&pi->nread);
            sleep(&pi->nwrite, &pi->lock);
        }

        if (!pi->readopen || copyin(p->pt, (char*)&ch, addr + (uint64)i, 1) < 0) {
            spinlock_release(&pi->lock);
            return -1;
        }
        pipe_data(pi)[pi->nwrite % pi->cap] = ch;
        pi->nwrite = pi->nwrite + 1;
    }
    wakeup(&pi->nread);
    spinlock_release(&pi->lock);
    return i;
}
