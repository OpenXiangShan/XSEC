// multi-process abstraction for minios

#include "inc/proc.h"
#include "inc/params.h"
#include "inc/vm.h"
#include "inc/kalloc.h"
#include "inc/riscv.h"
#include "inc/trap.h"

#define EXEC_ARG_MAX 16
#define EXEC_ARG_LEN 128
#define PROT_READ  0x1
#define PROT_WRITE 0x2
#define PROT_EXEC  0x4
#define MAP_SHARED    0x01
#define MAP_PRIVATE   0x02
#define MAP_FIXED     0x10
#define MAP_ANONYMOUS 0x20
#define MMAP_BASE (1UL << 30)

struct cpu cpus[NCPU];
struct proc proc[NPROC];
struct proc *initproc;

int nextpid = 1;
struct spinlock pid_lock;
struct spinlock wait_lock;

extern char trampoline[];  // points to trampoline.S
static void freeproc(struct proc* p);
static int execproc(struct proc* p, char* path, char argv[][EXEC_ARG_LEN], int argc);
static void proc_setcwd(struct proc* p, struct inode* cwd);
static void proc_dropcwd(struct proc* p);
static int mmap_range_free(struct proc* p, uint64 addr, uint64 len);
static int mmap_writeback(struct proc* p, struct vma* v, uint64 addr, uint64 len);
static int mmap_remove_range(struct proc* p, uint64 addr, uint64 len);
static void mmap_unmap_all(struct proc* p);
static int mmap_share_range(pagetable_t oldpt, pagetable_t newpt, uint64 start, uint64 end);

struct proc* myproc(void) {
    intr_disable_push();  // prevent unwanted context switch
    struct cpu* c = mycpu();
    struct proc* p = c->curr_proc;
    intr_disable_pop();  // allow interrupts again
    return p;
}

void sleep(void* chan, struct spinlock* lock) {
    struct proc* p = myproc();

    spinlock_acquire(&p->proc_lock);
    spinlock_release(lock);
    p->sleep_on_chan = chan;
    p->state = PCB_SLEEPING;
    sched();

    // now this process is waked up
    p->sleep_on_chan = NULL;

    spinlock_release(&p->proc_lock);
    spinlock_acquire(lock);
}

void wakeup(void* chan) {
    struct proc* p;
    for (p = proc; p < &proc[NPROC]; p++) {
        if (p != myproc()) {
            spinlock_acquire(&p->proc_lock);
            if (p->state == PCB_SLEEPING && p->sleep_on_chan == chan) {
                p->state = PCB_RUNNABLE;
            }
            spinlock_release(&p->proc_lock);
        }
    }
}

void proc_mapstacks(pagetable_t kpgtbl) {
    struct proc* p;
    for (p = proc; p < &proc[NPROC]; p++) {
        uint64 va = KSTACK((int)(p - proc));
        if (p->kstack_pa == 0) {
            panic("[proc] missing kernel stack page");
        }
        kvmmap(kpgtbl, va, p->kstack_pa, PGSIZE, RISCV_PTE_R | RISCV_PTE_W);
    }
}

void proc_init(void) {
    struct proc* p;
    spinlock_init(&pid_lock, "next pid lock - prevent updated by two processes");
    spinlock_init(&wait_lock, "wait lock - protect waiting parents are not lost");
    fileinit();
    for (p = proc; p < &proc[NPROC]; p++) {
        spinlock_init(&p->proc_lock, "process control block lock");
        p->state = PCB_UNUSED;
        p->kstack = KSTACK((int)(p - proc));
        p->kstack_pa = (uint64)kalloc();
        if (p->kstack_pa == 0) {
            panic("[proc] failed to allocate memory for proc kernel stack");
        }
    }
}

int allocpid(void) {
    int pid;
    spinlock_acquire(&pid_lock);
    pid = nextpid;
    nextpid = nextpid + 1;
    spinlock_release(&pid_lock);
    return pid;
}

static struct proc* allocproc(void) {
    struct proc* p;
    for (p = proc; p < &proc[NPROC]; p++) {
        spinlock_acquire(&p->proc_lock);
        if (p->state == PCB_UNUSED) {
            goto found;
        } else {
            spinlock_release(&p->proc_lock);
        }
    }
    return 0;

found:
    p->pid = allocpid();
    p->state = PCB_EMBRYO;
    memset(p->proc_ftab, 0, sizeof(p->proc_ftab));
    memset(p->vmas, 0, sizeof(p->vmas));
    p->cwd = NULL;

    if ((p->tf = (struct trapframe*)kalloc()) == NULL) {
        freeproc(p); spinlock_release(&p->proc_lock); return 0;
    }

    if ((p->pt = proc_pagetable(p)) == NULL) {
        freeproc(p); spinlock_release(&p->proc_lock); return 0;
    }

    memset(&p->ctx, 0, sizeof(p->ctx));
    p->ctx.ra = (uint64)forkret; p->ctx.sp = p->kstack + PGSIZE;

    return p;
}

static void proc_setcwd(struct proc* p, struct inode* cwd) {
    if (p->cwd) {
        iput(p->cwd);
    }
    p->cwd = cwd;
}

static void proc_dropcwd(struct proc* p) {
    proc_setcwd(p, NULL);
}

void proc_chcwd(struct proc* p, struct inode* cwd) {
    proc_setcwd(p, cwd);
}

static void freeproc(struct proc* p) {
    mmap_unmap_all(p);
    proc_dropcwd(p);
    if (p->tf) { kfree((void*)p->tf); } p->tf = NULL;
    if (p->pt) { proc_freepagetable(p->pt, p->vm_size, p->stack_base, p->stack_top); } p->pt = NULL;
    memset(p->proc_ftab, 0, sizeof(p->proc_ftab));
    memset(p->vmas, 0, sizeof(p->vmas));
    p->vm_size = 0; p->heap_start = 0; p->heap_size = 0; p->stack_base = 0; p->stack_top = 0;
    p->pid = 0; p->parent_proc = NULL; p->name[0] = '\0';
    p->sleep_on_chan = NULL; p->killed = 0; p->exit_state = 0; p->state = PCB_UNUSED;
}

static void proc_stdio_init(struct proc* p) {
    struct file* stdin = filealloc();
    struct file* stdout = filealloc();
    struct file* stderr = filealloc();

    if (stdin == NULL || stdout == NULL || stderr == NULL) {
        panic("[proc] failed to allocate stdio");
    }

    stdin->type = FD_DEVICE;
    stdin->readable = 1;
    stdin->writable = 0;
    stdin->major = CONSOLE_DEV;
    p->proc_ftab[0] = stdin;

    stdout->type = FD_DEVICE;
    stdout->readable = 0;
    stdout->writable = 1;
    stdout->major = CONSOLE_DEV;
    p->proc_ftab[1] = stdout;

    stderr->type = FD_DEVICE;
    stderr->readable = 0;
    stderr->writable = 1;
    stderr->major = CONSOLE_DEV;
    p->proc_ftab[2] = stderr;
}

pagetable_t proc_pagetable(struct proc* p) {
    pagetable_t pagetable;

    pagetable = uvmcreate(); if (pagetable == NULL) { return NULL; /* out of memory */ }
    if (mappages(pagetable, TRAMPOLINE, PGSIZE, (uint64)trampoline, RISCV_PTE_R | RISCV_PTE_X) < 0) {
        uvmfree(pagetable, 0); return 0; /* failed to map trampoline page */
    }
    if (mappages(pagetable, TRAPFRAME, PGSIZE, (uint64)(p->tf), RISCV_PTE_R | RISCV_PTE_W) < 0) {
        uvmunmap(pagetable, TRAMPOLINE, 1, 0); uvmfree(pagetable, 0); return 0; /* failed to map tf */
    }

    return pagetable;
}

void proc_freepagetable(pagetable_t pagetable, uint64 sz, uint64 stack_base, uint64 stack_top) {
    uvmunmap(pagetable, TRAMPOLINE, 1, 0);
    uvmunmap(pagetable, TRAPFRAME, 1, 0);
    if (stack_top > stack_base) {
        uvmunmap(pagetable, stack_base, (stack_top - stack_base) / PGSIZE, 1);
    }
    uvmfree(pagetable, sz);
}

void userinit(void) {
    struct proc* p = allocproc();
    initproc = p;
    struct inode* root = namei("/");
    if (root == NULL) {
        panic("[proc] init cwd failed");
    }
    proc_setcwd(p, root);
    proc_stdio_init(p);
    if (execproc(p, "/init", NULL, 0) < 0) {
        panic("[proc] first process user code exec failed");
    }
    safestrcpy(p->name, "init", sizeof(p->name));
    p->state = PCB_RUNNABLE;
    spinlock_release(&p->proc_lock);  // process entry block lock is acquired in allocproc
}

static int execproc(struct proc* p, char* path, char argv[][EXEC_ARG_LEN], int argc) {
    struct inode* ip;
    pagetable_t oldpt, newpt;
    uint64 oldsz, old_stack_base, old_stack_top, sz, filesz, heap_start, stackbase, stacktop, sp;
    uint64 uargv[EXEC_ARG_MAX + 1];
    char* mem;
    struct trapframe saved_tf;

    if (argc < 0 || argc > EXEC_ARG_MAX) {
        return -1;
    }

    ip = namei_at(p->cwd, path);
    if (ip == NULL) {
        return -1;
    }

    ilock(ip);
    if (ip->type != MINIOS_T_FILE || ip->size == 0) {
        iunlock(ip);
        iput(ip);
        return -1;
    }
    if (PGROUNDUP((uint64)ip->size) >= TRAPFRAME - USTACK_PAGES * PGSIZE) {
        iunlock(ip);
        iput(ip);
        return -1;
    }

    newpt = proc_pagetable(p);
    if (newpt == NULL) {
        iunlock(ip);
        iput(ip);
        return -1;
    }

    filesz = ip->size;
    sz = PGROUNDUP(filesz);
    if (sz == 0) {
        sz = PGSIZE;
    }
    if (uvmalloc(newpt, 0, sz, RISCV_PTE_W | RISCV_PTE_X) != sz) {
        proc_freepagetable(newpt, 0, 0, 0);
        iunlock(ip);
        iput(ip);
        return -1;
    }

    mem = (char*)kalloc();
    if (mem == NULL) {
        proc_freepagetable(newpt, sz, 0, 0);
        iunlock(ip);
        iput(ip);
        return -1;
    }

    for (uint off = 0; off < filesz; off = off + PGSIZE) {
        uint n = filesz - off;
        if (n > PGSIZE) {
            n = PGSIZE;
        }
        memset(mem, 0, PGSIZE);
        if (readi(ip, mem, off, n) != (int)n) {
            kfree(mem);
            proc_freepagetable(newpt, sz, 0, 0);
            iunlock(ip);
            iput(ip);
            return -1;
        }
        if (copyout(newpt, off, mem, n) < 0) {
            kfree(mem);
            proc_freepagetable(newpt, sz, 0, 0);
            iunlock(ip);
            iput(ip);
            return -1;
        }
    }
    kfree(mem);
    iunlock(ip);
    iput(ip);

    heap_start = sz;
    stacktop = TRAPFRAME;
    stackbase = stacktop - USTACK_PAGES * PGSIZE;
    if (heap_start > stackbase) {
        proc_freepagetable(newpt, sz, 0, 0);
        return -1;
    }
    if (uvmalloc(newpt, stacktop - PGSIZE, stacktop, RISCV_PTE_W) != stacktop) {
        proc_freepagetable(newpt, sz, 0, 0);
        return -1;
    }
    sp = stacktop;
    memset(uargv, 0, sizeof(uargv));

    if (argc == 0) {
        argc = 1;
        argv = NULL;
    }

    for (int i = argc - 1; i >= 0; i = i - 1) {
        char* arg = (argv == NULL) ? path : argv[i];
        uint64 len = 0;

        while (len < EXEC_ARG_LEN && arg[len] != '\0') {
            len = len + 1;
        }
        if (len == EXEC_ARG_LEN) {
            proc_freepagetable(newpt, sz, stacktop - PGSIZE, stacktop);
            return -1;
        }
        len = len + 1;
        sp = (sp - len) & ~15UL;
        if (sp < stacktop - PGSIZE) {
            proc_freepagetable(newpt, sz, stacktop - PGSIZE, stacktop);
            return -1;
        }
        if (copyout(newpt, sp, arg, len) < 0) {
            proc_freepagetable(newpt, sz, stacktop - PGSIZE, stacktop);
            return -1;
        }
        uargv[i] = sp;
    }

    sp = (sp - (uint64)((argc + 1) * sizeof(uint64))) & ~15UL;
    if (sp < stacktop - PGSIZE ||
        copyout(newpt, sp, (char*)uargv, (uint64)((argc + 1) * sizeof(uint64))) < 0) {
        proc_freepagetable(newpt, sz, stacktop - PGSIZE, stacktop);
        return -1;
    }

    oldpt = p->pt;
    oldsz = p->vm_size;
    old_stack_base = p->stack_base;
    old_stack_top = p->stack_top;
    mmap_unmap_all(p);
    p->pt = newpt;
    p->heap_start = heap_start;
    p->heap_size = heap_start;
    p->stack_base = stackbase;
    p->stack_top = stacktop;
    p->vm_size = heap_start;
    saved_tf = *p->tf;
    memset(p->tf, 0, sizeof(*p->tf));
    p->tf->kernel_satp = saved_tf.kernel_satp;
    p->tf->kernel_sp = saved_tf.kernel_sp;
    p->tf->kernel_trap = saved_tf.kernel_trap;
    p->tf->kernel_hartid = saved_tf.kernel_hartid;
    p->tf->epc = 0;
    p->tf->sp = sp;
    p->tf->a0 = (uint64)argc;
    p->tf->a1 = sp;
    safestrcpy(p->name, path[0] == '/' ? path + 1 : path, sizeof(p->name));

    if (oldpt) {
        proc_freepagetable(oldpt, oldsz, old_stack_base, old_stack_top);
    }
    return 0;
}

int kexec(char* path) {
    return execproc(myproc(), path, NULL, 0);
}

int kexecv(char* path, char argv[][EXEC_ARG_LEN], int argc) {
    return execproc(myproc(), path, argv, argc);
}

uint64 growproc(int n) {
    uint64 oldsz, newsz; struct proc* p = myproc();
    oldsz = p->heap_size;
    if (n > 0) {
        if (oldsz > p->stack_base || (uint64)n > p->stack_base - oldsz) { return (uint64)-1; }
        newsz = oldsz + (uint64)n;
        if (uvmalloc(p->pt, oldsz, newsz, RISCV_PTE_W) != newsz) { return (uint64)-1; }
    } else if (n < 0) {
        uint64 dec = (uint64)(-(sint64)n);
        if (dec > oldsz - p->heap_start) { return (uint64)-1; }
        newsz = oldsz - dec;
        newsz = uvmdealloc(p->pt, oldsz, newsz);
    } else {
        newsz = oldsz;
    }
    p->heap_size = newsz;
    p->vm_size = newsz;
    return oldsz;
}

static int vma_overlaps(struct vma* v, uint64 addr, uint64 len) {
    uint64 end = addr + len;
    uint64 vend = v->addr + v->len;

    return v->used && addr < vend && v->addr < end;
}

static int mmap_bounds_ok(struct proc* p, uint64 addr, uint64 len) {
    uint64 end = addr + len;

    if (len == 0 || end < addr || end > p->stack_base) {
        return 0;
    }
    if (addr < p->heap_size) {
        return 0;
    }
    return 1;
}

static int mmap_range_free(struct proc* p, uint64 addr, uint64 len) {
    if (!mmap_bounds_ok(p, addr, len)) {
        return 0;
    }
    for (int i = 0; i < NVMA; i = i + 1) {
        if (vma_overlaps(&p->vmas[i], addr, len)) {
            return 0;
        }
    }
    return 1;
}

static int mmap_pte_perm(int prot) {
    int perm = RISCV_PTE_U;

    if (prot & PROT_READ) {
        perm |= RISCV_PTE_R;
    }
    if (prot & PROT_WRITE) {
        perm |= RISCV_PTE_W | RISCV_PTE_R;
    }
    if (prot & PROT_EXEC) {
        perm |= RISCV_PTE_X | RISCV_PTE_R;
    }
    return perm;
}

static uint64 mmap_find_addr(struct proc* p, uint64 len) {
    uint64 addr = MMAP_BASE;

    if (addr < PGROUNDUP(p->heap_size)) {
        addr = PGROUNDUP(p->heap_size);
    }
    while (addr + len >= addr && addr + len <= p->stack_base) {
        if (mmap_range_free(p, addr, len)) {
            return addr;
        }
        addr = addr + len;
    }
    return 0;
}

static int mmap_read_file_page(struct file* f, char* mem, uint64 file_offset) {
    int n;

    if (file_offset > 0xffffffffUL) {
        return -1;
    }
    ilock(f->ip);
    if (f->ip->type != MINIOS_T_FILE) {
        iunlock(f->ip);
        return -1;
    }
    n = readi(f->ip, mem, (uint)file_offset, PGSIZE);
    iunlock(f->ip);
    if (n < 0) {
        return -1;
    }
    return 0;
}

static int mmap_write_file_page(struct file* f, char* mem, uint64 file_offset, uint64 n) {
    int r;

    if (file_offset > 0xffffffffUL || n > 0xffffffffUL) {
        return -1;
    }
    ilock(f->ip);
    if (f->ip->type != MINIOS_T_FILE) {
        iunlock(f->ip);
        return -1;
    }
    r = writei(f->ip, mem, (uint)file_offset, (uint)n);
    iunlock(f->ip);
    return r == (int)n ? 0 : -1;
}

static int mmap_writeback(struct proc* p, struct vma* v, uint64 addr, uint64 len) {
    uint64 start;
    uint64 end;

    if (v->file == NULL || (v->flags & MAP_SHARED) == 0 || (v->prot & PROT_WRITE) == 0) {
        return 0;
    }

    start = PGROUNDDOWN(addr);
    end = PGROUNDUP(addr + len);
    for (uint64 va = start; va < end; va = va + PGSIZE) {
        pte_t* pte = walk(p->pt, va, 0);
        uint64 page_start;
        uint64 page_end;
        uint64 dirty_start;
        uint64 dirty_end;
        uint64 file_offset;

        if (pte == NULL || (*pte & RISCV_PTE_V) == 0) {
            continue;
        }
        if ((*pte & RISCV_PTE_D) == 0) {
            continue;
        }
        page_start = va;
        page_end = va + PGSIZE;
        dirty_start = addr > page_start ? addr : page_start;
        dirty_end = addr + len < page_end ? addr + len : page_end;
        file_offset = v->file_offset + (dirty_start - v->addr);
        if (mmap_write_file_page(v->file, (char*)PTE2PA(*pte) + (dirty_start - va),
                                 file_offset, dirty_end - dirty_start) < 0) {
            return -1;
        }
        *pte = *pte & ~RISCV_PTE_D;
    }
    return 0;
}

static int mmap_trim_vma(struct proc* p, int idx, uint64 addr, uint64 len) {
    struct vma* v = &p->vmas[idx];
    uint64 end = addr + len;
    uint64 vend = v->addr + v->len;

    if (addr == v->addr && end == vend) {
        if (v->file != NULL) {
            fileclose(v->file);
        }
        memset(v, 0, sizeof(*v));
        return 0;
    }
    if (addr == v->addr) {
        v->addr = end;
        v->file_offset = v->file_offset + len;
        v->len = vend - end;
        return 0;
    }
    if (end == vend) {
        v->len = addr - v->addr;
        return 0;
    }
    for (int j = 0; j < NVMA; j = j + 1) {
        if (!p->vmas[j].used) {
            p->vmas[j] = *v;
            p->vmas[j].addr = end;
            p->vmas[j].file_offset = v->file_offset + (end - v->addr);
            p->vmas[j].len = vend - end;
            if (p->vmas[j].file != NULL) {
                filedup(p->vmas[j].file);
            }
            v->len = addr - v->addr;
            return 0;
        }
    }
    return -1;
}

static int mmap_can_trim_vma(struct proc* p, int idx, uint64 addr, uint64 len) {
    struct vma* v = &p->vmas[idx];
    uint64 end = addr + len;
    uint64 vend = v->addr + v->len;

    if (!(addr > v->addr && end < vend)) {
        return 1;
    }
    for (int j = 0; j < NVMA; j = j + 1) {
        if (j != idx && !p->vmas[j].used) {
            return 1;
        }
    }
    return 0;
}

static int mmap_remove_range(struct proc* p, uint64 addr, uint64 len) {
    uint64 end = addr + len;

    for (int i = 0; i < NVMA; i = i + 1) {
        struct vma* v = &p->vmas[i];
        uint64 vend;

        if (!v->used) {
            continue;
        }
        vend = v->addr + v->len;
        if (!(addr >= v->addr && end <= vend)) {
            continue;
        }
        if (!mmap_can_trim_vma(p, i, addr, len)) {
            return -1;
        }
        if (mmap_writeback(p, v, addr, len) < 0) {
            return -1;
        }
        uvmunmap(p->pt, addr, len / PGSIZE, 1);
        sfence_vma();
        return mmap_trim_vma(p, i, addr, len);
    }
    return -1;
}

static int mmap_share_range(pagetable_t oldpt, pagetable_t newpt, uint64 start, uint64 end) {
    start = PGROUNDDOWN(start);
    end = PGROUNDUP(end);

    for (uint64 va = start; va < end; va = va + PGSIZE) {
        pte_t* pte = walk(oldpt, va, 0);
        uint64 pa;
        uint flags;

        if (pte == NULL || (*pte & RISCV_PTE_V) == 0) {
            continue;
        }
        pa = PTE2PA(*pte);
        flags = PTE_FLAGS(*pte);
        kref((void*)pa);
        if (mappages(newpt, va, PGSIZE, pa, flags) != 0) {
            kfree((void*)pa);
            uvmunmap(newpt, start, (va - start) / PGSIZE, 1);
            return -1;
        }
        pte_t* newpte = walk(newpt, va, 0);
        *pte = *pte & ~RISCV_PTE_D;
        if (newpte != NULL) {
            *newpte = *newpte & ~RISCV_PTE_D;
        }
    }
    sfence_vma();
    return 0;
}

static void mmap_unmap_all(struct proc* p) {
    for (int i = 0; i < NVMA; i = i + 1) {
        struct vma* v = &p->vmas[i];

        if (!v->used) {
            continue;
        }
        if (p->pt != NULL) {
            (void)mmap_writeback(p, v, v->addr, v->len);
            uvmunmap(p->pt, v->addr, v->len / PGSIZE, 1);
        }
        if (v->file != NULL) {
            fileclose(v->file);
        }
        memset(v, 0, sizeof(*v));
    }
    sfence_vma();
}

void proc_mmap_reset(struct proc* p) {
    mmap_unmap_all(p);
}

uint64 kmmap(uint64 addr, uint64 length, int prot, int flags, int fd, uint64 offset) {
    struct proc* p = myproc();
    struct file* f = NULL;
    struct vma* slot = NULL;
    uint64 len;
    int maptype;
    int perm;

    if (length == 0 || (prot & ~(PROT_READ | PROT_WRITE | PROT_EXEC)) != 0) {
        return (uint64)-1;
    }
    if ((offset % PGSIZE) != 0) {
        return (uint64)-1;
    }
    maptype = flags & (MAP_SHARED | MAP_PRIVATE);
    if (maptype != MAP_SHARED && maptype != MAP_PRIVATE) {
        return (uint64)-1;
    }
    if ((flags & ~(MAP_SHARED | MAP_PRIVATE | MAP_FIXED | MAP_ANONYMOUS)) != 0) {
        return (uint64)-1;
    }
    len = PGROUNDUP(length);
    if (len == 0 || len < length) {
        return (uint64)-1;
    }

    for (int i = 0; i < NVMA; i = i + 1) {
        if (!p->vmas[i].used) {
            slot = &p->vmas[i];
            break;
        }
    }
    if (slot == NULL) {
        return (uint64)-1;
    }

    if ((flags & MAP_ANONYMOUS) == 0) {
        if (fd < 0 || fd >= NOFILE || (f = p->proc_ftab[fd]) == NULL || f->type != FD_INODE) {
            return (uint64)-1;
        }
        if ((prot & PROT_READ) && !f->readable) {
            return (uint64)-1;
        }
        if ((flags & MAP_SHARED) && (prot & PROT_WRITE) && !f->writable) {
            return (uint64)-1;
        }
    }

    if (addr != 0) {
        if (addr % PGSIZE != 0) {
            return (uint64)-1;
        }
        if ((flags & MAP_FIXED) != 0) {
            uint64 end = addr + len;
            if (!mmap_bounds_ok(p, addr, len)) {
                return (uint64)-1;
            }
            for (int i = 0; i < NVMA; i = i + 1) {
                if (vma_overlaps(&p->vmas[i], addr, len)) {
                    uint64 ov_start = p->vmas[i].addr > addr ? p->vmas[i].addr : addr;
                    uint64 ov_end = p->vmas[i].addr + p->vmas[i].len < end ?
                                    p->vmas[i].addr + p->vmas[i].len : end;
                    if (mmap_remove_range(p, ov_start, ov_end - ov_start) < 0) {
                        return (uint64)-1;
                    }
                    i = -1;
                }
            }
        } else if (!mmap_range_free(p, addr, len)) {
            return (uint64)-1;
        }
    } else if ((flags & MAP_FIXED) != 0) {
        return (uint64)-1;
    } else {
        addr = mmap_find_addr(p, len);
        if (addr == 0) {
            return (uint64)-1;
        }
    }

    perm = mmap_pte_perm(prot);
    if (perm & (RISCV_PTE_R | RISCV_PTE_W | RISCV_PTE_X)) {
        for (uint64 off = 0; off < len; off = off + PGSIZE) {
            char* mem = (char*)kalloc();
            if (mem == NULL) {
                uvmunmap(p->pt, addr, off / PGSIZE, 1);
                return (uint64)-1;
            }
            memset(mem, 0, PGSIZE);
            if (f != NULL && mmap_read_file_page(f, mem, offset + off) < 0) {
                kfree(mem);
                uvmunmap(p->pt, addr, off / PGSIZE, 1);
                return (uint64)-1;
            }
            if (mappages(p->pt, addr + off, PGSIZE, (uint64)mem, perm) != 0) {
                kfree(mem);
                uvmunmap(p->pt, addr, off / PGSIZE, 1);
                return (uint64)-1;
            }
            pte_t* pte = walk(p->pt, addr + off, 0);
            if (pte != NULL) {
                *pte = *pte & ~RISCV_PTE_D;
            }
        }
    }
    sfence_vma();

    slot->used = 1;
    slot->addr = addr;
    slot->len = len;
    slot->prot = prot;
    slot->flags = flags;
    slot->file_offset = offset;
    slot->file = f == NULL ? NULL : filedup(f);
    return addr;
}

int kmunmap(uint64 addr, uint64 length) {
    struct proc* p = myproc();
    uint64 len;

    if (addr == 0 || (addr % PGSIZE) != 0 || length == 0) {
        return -1;
    }
    len = PGROUNDUP(length);
    if (len == 0 || len < length || addr + len < addr) {
        return -1;
    }
    return mmap_remove_range(p, addr, len);
}

void scheduler(void) {
    struct proc* p; struct cpu* c = mycpu(); c->curr_proc = NULL;
    for (;;) {
        intr_on();
        intr_off();

        int found = 0;
        for (p = proc; p < &proc[NPROC]; p++) {
            spinlock_acquire(&p->proc_lock);
            if (p->state == PCB_RUNNABLE) {
                // switch to the picked process, this process need to unlock the spinlock
                // and reacquire the lock when comming back to the scheduler
                p->state = PCB_RUNNING; c->curr_proc = p;
                swtch(&c->context, &p->ctx);

                // If control reaches here, imples that the picked process has finished running
                // so the os need to enter a new loop
                c->curr_proc = 0; found = 1;
            }
            spinlock_release(&p->proc_lock);
        }
        if (found == 0) {
            for (volatile int i = 0; i < 10000; i = i + 1) {
                ;
            }
        }
    }
}

void sched(void) {
    int intena;
    struct cpu* c = mycpu();
    struct proc* p = c->curr_proc;

    if (!spinlock_holding(&p->proc_lock)) { panic("[proc] need to hold proc lock in sched"); }
    if (c->noff != 1) { panic("[proc] should only have proc lock when entering sched"); }
    if (p->state == PCB_RUNNING) { panic("[proc] proc state should not be RUNNING in sched"); }
    if (intr_get()) { panic("[proc] interrupt is still enabled in sched"); }

    intena = c->intena;
    swtch(&p->ctx, &c->context);
    c->intena = intena;
}

void yield(void) {
    struct proc* p = mycpu()->curr_proc;
    spinlock_acquire(&p->proc_lock);
    p->state = PCB_RUNNABLE;
    sched();
    spinlock_release(&p->proc_lock);
}

void forkret(void) {
    static int first = 1;
    struct proc* p = myproc();

    // since we return from scheduler, we are still holding the process lock
    // so we release it here
    spinlock_release(&p->proc_lock);

    if (first) {
        first = 0;
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
    }

    userret_to_trampoline();
}

void userret_to_trampoline(void) {
    extern char trampoline[];
    extern char userret[];
    struct proc* p = mycpu()->curr_proc;

    prepare_return();
    #ifdef CONFIG_USE_SV39
    uint64 satp = MAKE_SATP_SV39(p->pt);
    #endif

    #ifdef CONFIG_USE_SV48
    uint64 satp = MAKE_SATP_SV48(p->pt);
    #endif

    #ifdef CONFIG_USE_SV57
    uint64 satp = MAKE_SATP_SV57(p->pt);
    #endif

    // return to user space, install user page table
    uint64 trampoline_userret = TRAMPOLINE + (userret - trampoline);
    ((void (*)(uint64))trampoline_userret)(satp);
}

int kfork(void) {
    int i, pid; struct proc* np; struct proc* p = myproc();
    if ((np = allocproc()) == NULL) { return -1; /* failed to allocate PCB */ }
    np->vm_size = p->vm_size;
    np->heap_start = p->heap_start;
    np->heap_size = p->heap_size;
    np->stack_base = p->stack_base;
    np->stack_top = p->stack_top;
    if (uvmcopy(p->pt, np->pt, p->vm_size) < 0) { /* failed to copy virt mem */
        freeproc(np); spinlock_release(&np->proc_lock); return -1;
    }
    if (uvmcopyrange(p->pt, np->pt, p->stack_base, p->stack_top) < 0) {
        freeproc(np); spinlock_release(&np->proc_lock); return -1;
    }
    for (i = 0; i < NVMA; i = i + 1) {
        if (!p->vmas[i].used) {
            continue;
        }
        np->vmas[i] = p->vmas[i];
        if (np->vmas[i].file != NULL) {
            filedup(np->vmas[i].file);
        }
        if ((p->vmas[i].flags & MAP_SHARED) != 0) {
            if (mmap_share_range(p->pt, np->pt, p->vmas[i].addr, p->vmas[i].addr + p->vmas[i].len) < 0) {
                freeproc(np); spinlock_release(&np->proc_lock); return -1;
            }
        } else if (uvmcopyrange(p->pt, np->pt, p->vmas[i].addr, p->vmas[i].addr + p->vmas[i].len) < 0) {
            freeproc(np); spinlock_release(&np->proc_lock); return -1;
        }
    }
    *(np->tf) = *(p->tf); np->tf->a0 = 0;
    for (i = 0; i < NOFILE; i = i + 1) {
        if (p->proc_ftab[i]) {
            np->proc_ftab[i] = filedup(p->proc_ftab[i]);
        }
    }
    if (p->cwd) {
        proc_setcwd(np, idup(p->cwd));
    }

    safestrcpy(np->name, p->name, sizeof(p->name));
    pid = np->pid; spinlock_release(&np->proc_lock);

    spinlock_acquire(&wait_lock); np->parent_proc = p; spinlock_release(&wait_lock);
    spinlock_acquire(&np->proc_lock); np->state = PCB_RUNNABLE; spinlock_release(&np->proc_lock);

    return pid;
}

// pass p's child to initproc, caller must hold wait_lock
void reparent(struct proc *p) {
  struct proc *pp;
  for (pp = proc; pp < &proc[NPROC]; pp++) {
    if (pp->parent_proc == p) {
      pp->parent_proc = initproc;
      wakeup(initproc);
    }
  }
}

void kexit(int status) {
    int fd;
    struct proc* p = myproc();
    if (p == initproc) { panic("[proc] initproc can't exit"); }
    for (fd = 0; fd < NOFILE; fd = fd + 1) {
        if (p->proc_ftab[fd]) {
            struct file* f = p->proc_ftab[fd];
            p->proc_ftab[fd] = NULL;
            fileclose(f);
        }
    }

    proc_dropcwd(p);

    spinlock_acquire(&wait_lock);
    reparent(p);
    wakeup(p->parent_proc);
    spinlock_acquire(&p->proc_lock);
    p->exit_state = status;
    p->state = PCB_ZOMBIE;
    spinlock_release(&wait_lock);

    sched();
    panic("[proc] exit proc called sched, should not reach here");
}

int kwait(uint64 addr) {
    struct proc* pp; int havekids, pid; struct proc* p = myproc();

    spinlock_acquire(&wait_lock);
    for (;;) {
        havekids = 0;
        for (pp = proc; pp < &proc[NPROC]; pp++) {
            if (pp->parent_proc == p) {
                spinlock_acquire(&pp->proc_lock);
                havekids = 1;
                if (pp->state == PCB_ZOMBIE) {
                    pid = pp->pid;
                    if (addr != 0 && copyout(p->pt, addr, (char*)&pp->exit_state, sizeof(pp->exit_state)) < 0) {
                        spinlock_release(&pp->proc_lock); spinlock_release(&wait_lock); return -1;
                    }
                    freeproc(pp); spinlock_release(&pp->proc_lock); spinlock_release(&wait_lock); return pid;
                }
                spinlock_release(&pp->proc_lock);
            }
        }

        if (!havekids || killed(p)) { spinlock_release(&wait_lock); return -1; }
        sleep(p, &wait_lock);
    }
}

int kkill(int pid) {
    struct proc* p;
    for (p = proc; p < &proc[NPROC]; p++) {
        spinlock_acquire(&p->proc_lock);
        if (p->pid == pid) {
            p->killed = 1;
            if (p->state == PCB_SLEEPING) { p->state = PCB_RUNNABLE; }
            spinlock_release(&p->proc_lock); return 0;
        }
        spinlock_release(&p->proc_lock);
    }
    return -1;
}

void setkilled(struct proc *p) {
  spinlock_acquire(&p->proc_lock);
  p->killed = 1;
  spinlock_release(&p->proc_lock);
}

int killed(struct proc *p) {
  int k;
  spinlock_acquire(&p->proc_lock);
  k = p->killed;
  spinlock_release(&p->proc_lock);
  return k;
}
