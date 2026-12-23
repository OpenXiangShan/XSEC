#include "inc/fs.h"
#include "inc/buf.h"
#include "inc/type.h"
#include "inc/params.h"
#include "inc/spinlock.h"

static struct superblock sb;

struct {
    struct spinlock lock;
    struct inode inode[NINODE];
} icache;

static struct sleeplock alloc_lock;

static int namecmp(const char* a, const char* b) {
    for (int i = 0; i < MINIOS_DIRSIZ; i = i + 1) {
        if (a[i] != b[i]) {
            return (uchar)a[i] - (uchar)b[i];
        }
        if (a[i] == '\0') {
            return 0;
        }
    }
    return 0;
}

static char* skipelem(char* path, char* name) {
    while (*path == '/') {
        path++;
    }
    if (*path == '\0') {
        return NULL;
    }

    char* s = path;
    while (*path != '/' && *path != '\0') {
        path++;
    }

    int len = path - s;
    if (len >= MINIOS_DIRSIZ) {
        len = MINIOS_DIRSIZ;
    }
    memset(name, 0, MINIOS_DIRSIZ);
    memmove(name, s, len);

    while (*path == '/') {
        path++;
    }
    return path;
}

static void readsb(uint dev, struct superblock* dst) {
    struct buf b;
    bread(dev, 1, &b);
    memmove(dst, b.data, sizeof(*dst));
}

void fsinit(uint dev) {
    readsb(dev, &sb);
    if (sb.magic != MINIOS_MAGIC) {
        panic("[fs] bad superblock magic");
    }

    sleeplock_init(&alloc_lock, "fs alloc");
    spinlock_init(&icache.lock, "inode cache");
    for (int i = 0; i < NINODE; i = i + 1) {
        sleeplock_init(&icache.inode[i].lock, "inode");
    }
}

struct inode* iget(uint dev, uint inum) {
    struct inode* empty = NULL;

    spinlock_acquire(&icache.lock);
    for (int i = 0; i < NINODE; i = i + 1) {
        struct inode* ip = &icache.inode[i];
        if (ip->ref > 0 && ip->dev == dev && ip->inum == inum) {
            ip->ref++;
            spinlock_release(&icache.lock);
            return ip;
        }
        if (empty == NULL && ip->ref == 0) {
            empty = ip;
        }
    }

    if (empty == NULL) {
        spinlock_release(&icache.lock);
        panic("[fs] inode cache exhausted");
    }

    empty->dev = dev;
    empty->inum = inum;
    empty->ref = 1;
    empty->valid = 0;
    spinlock_release(&icache.lock);
    return empty;
}

void ilock(struct inode* ip) {
    struct buf b;
    struct dinode* dip;

    if (ip == NULL || ip->ref < 1) {
        panic("[fs] ilock");
    }

    sleeplock_acquire(&ip->lock);
    if (!ip->valid) {
        bread(ip->dev, MINIOS_IBLOCK(ip->inum, sb), &b);
        dip = (struct dinode*)b.data + (ip->inum % MINIOS_IPB);
        ip->type = dip->type;
        ip->major = dip->major;
        ip->minor = dip->minor;
        ip->nlink = dip->nlink;
        ip->size = dip->size;
        memmove((char*)ip->addrs, (char*)dip->addrs, sizeof(ip->addrs));
        ip->valid = 1;
        if (ip->type == MINIOS_T_UNUSED) {
            panic("[fs] inode type unused");
        }
    }
}

void iunlock(struct inode* ip) {
    if (ip == NULL || !ip->valid) {
        panic("[fs] iunlock");
    }
    sleeplock_release(&ip->lock);
}

static void iupdate(struct inode* ip) {
    struct buf b;
    struct dinode* dip;

    bread(ip->dev, MINIOS_IBLOCK(ip->inum, sb), &b);
    dip = (struct dinode*)b.data + (ip->inum % MINIOS_IPB);
    dip->type = ip->type;
    dip->major = ip->major;
    dip->minor = ip->minor;
    dip->nlink = ip->nlink;
    dip->size = ip->size;
    memmove((char*)dip->addrs, (char*)ip->addrs, sizeof(ip->addrs));
    bwrite(ip->dev, MINIOS_IBLOCK(ip->inum, sb), &b);
}

static void bfree(uint dev, uint blockno) {
    struct buf b;
    uint bit = blockno % MINIOS_BPB;
    uint mask = 1 << (bit % 8);

    if (blockno >= sb.size) {
        panic("[fs] bfree block out of range");
    }

    sleeplock_acquire(&alloc_lock);
    bread(dev, MINIOS_BBLOCK(blockno, sb), &b);
    if ((b.data[bit / 8] & mask) == 0) {
        sleeplock_release(&alloc_lock);
        panic("[fs] bfree free block");
    }
    b.data[bit / 8] &= ~mask;
    bwrite(dev, MINIOS_BBLOCK(blockno, sb), &b);
    sleeplock_release(&alloc_lock);
}

static void itrunc(struct inode* ip) {
    for (int i = 0; i < MINIOS_NDIRECT; i = i + 1) {
        if (ip->addrs[i] != 0) {
            bfree(ip->dev, ip->addrs[i]);
            ip->addrs[i] = 0;
        }
    }
    ip->size = 0;
    iupdate(ip);
}

void iput(struct inode* ip) {
    spinlock_acquire(&icache.lock);
    if (ip->ref < 1) {
        spinlock_release(&icache.lock);
        panic("[fs] iput");
    }

    if (ip->ref == 1 && ip->valid && ip->nlink == 0) {
        sleeplock_acquire(&ip->lock);
        spinlock_release(&icache.lock);

        itrunc(ip);
        ip->type = MINIOS_T_UNUSED;
        iupdate(ip);
        sleeplock_release(&ip->lock);

        spinlock_acquire(&icache.lock);
        ip->valid = 0;
    }

    ip->ref--;
    spinlock_release(&icache.lock);
}

struct inode* idup(struct inode* ip) {
    spinlock_acquire(&icache.lock);
    if (ip->ref < 1) {
        spinlock_release(&icache.lock);
        panic("[fs] idup");
    }
    ip->ref++;
    spinlock_release(&icache.lock);
    return ip;
}

static uint balloc(uint dev) {
    struct buf b;

    sleeplock_acquire(&alloc_lock);
    for (uint blockno = 0; blockno < sb.size; blockno = blockno + MINIOS_BPB) {
        bread(dev, MINIOS_BBLOCK(blockno, sb), &b);
        for (uint bit = 0; bit < MINIOS_BPB && blockno + bit < sb.size; bit = bit + 1) {
            uint mask = 1 << (bit % 8);
            if ((b.data[bit / 8] & mask) == 0) {
                b.data[bit / 8] |= mask;
                bwrite(dev, MINIOS_BBLOCK(blockno, sb), &b);
                memset(b.data, 0, MINIOS_BSIZE);
                bwrite(dev, blockno + bit, &b);
                sleeplock_release(&alloc_lock);
                return blockno + bit;
            }
        }
    }
    sleeplock_release(&alloc_lock);
    return 0;
}

static struct inode* ialloc(uint dev, short type) {
    struct buf b;
    struct dinode* dip;

    sleeplock_acquire(&alloc_lock);
    for (uint inum = 1; inum < sb.ninodes; inum = inum + 1) {
        bread(dev, MINIOS_IBLOCK(inum, sb), &b);
        dip = (struct dinode*)b.data + (inum % MINIOS_IPB);
        if (dip->type == MINIOS_T_UNUSED) {
            memset(dip, 0, sizeof(*dip));
            dip->type = type;
            dip->nlink = 1;
            bwrite(dev, MINIOS_IBLOCK(inum, sb), &b);
            sleeplock_release(&alloc_lock);
            return iget(dev, inum);
        }
    }
    sleeplock_release(&alloc_lock);
    return NULL;
}

static uint bmap(struct inode* ip, uint bn) {
    if (bn < MINIOS_NDIRECT) {
        if (ip->addrs[bn] == 0) {
            ip->addrs[bn] = balloc(ip->dev);
            if (ip->addrs[bn] == 0) {
                return 0;
            }
        }
        return ip->addrs[bn];
    }
    return 0;
}

static uint rbmap(struct inode* ip, uint bn) {
    if (bn < MINIOS_NDIRECT) {
        return ip->addrs[bn];
    }
    return 0;
}

int readi(struct inode* ip, char* dst, uint off, uint n) {
    struct buf b;
    uint total;

    if (off > ip->size || off + n < off) {
        return 0;
    }
    if (off + n > ip->size) {
        n = ip->size - off;
    }

    for (total = 0; total < n;) {
        uint blockno = rbmap(ip, off / MINIOS_BSIZE);
        uint m = MINIOS_BSIZE - off % MINIOS_BSIZE;
        if (m > n - total) {
            m = n - total;
        }
        if (blockno == 0) {
            memset(dst, 0, m);
            total = total + m;
            off = off + m;
            dst = dst + m;
            continue;
        }
        bread(ip->dev, blockno, &b);
        memmove(dst, (char*)b.data + (off % MINIOS_BSIZE), m);
        total = total + m;
        off = off + m;
        dst = dst + m;
    }
    return n;
}

int writei(struct inode* ip, char* src, uint off, uint n) {
    struct buf b;
    uint total;

    if (off + n < off) {
        return -1;
    }
    if ((off + n + MINIOS_BSIZE - 1) / MINIOS_BSIZE > MINIOS_NDIRECT) {
        return -1;
    }

    for (total = 0; total < n;) {
        uint blockno = bmap(ip, off / MINIOS_BSIZE);
        uint m = MINIOS_BSIZE - off % MINIOS_BSIZE;
        if (m > n - total) {
            m = n - total;
        }
        if (blockno == 0) {
            return -1;
        }
        bread(ip->dev, blockno, &b);
        memmove((char*)b.data + (off % MINIOS_BSIZE), src, m);
        bwrite(ip->dev, blockno, &b);
        total = total + m;
        off = off + m;
        src = src + m;
    }

    if (off > ip->size) {
        ip->size = off;
    }
    iupdate(ip);
    return n;
}

static struct inode* dirlookup(struct inode* dp, char* name, uint* poff) {
    struct dirent de;

    if (dp->type != MINIOS_T_DIR) {
        panic("[fs] dirlookup on non-directory");
    }

    for (uint off = 0; off < dp->size; off = off + sizeof(de)) {
        if (readi(dp, (char*)&de, off, sizeof(de)) != sizeof(de)) {
            panic("[fs] dirlookup read");
        }
        if (de.inum == 0) {
            continue;
        }
        if (namecmp(name, de.name) == 0) {
            if (poff != NULL) {
                *poff = off;
            }
            return iget(dp->dev, de.inum);
        }
    }
    return NULL;
}

static struct inode* namex(struct inode* cwd, char* path, int nameiparent, char* name) {
    char elem[MINIOS_DIRSIZ];
    struct inode* ip;

    if (path[0] == '/' || cwd == NULL) {
        ip = iget(1, MINIOS_ROOTINO);
    } else {
        ip = idup(cwd);
    }

    while ((path = skipelem(path, elem)) != NULL) {
        ilock(ip);
        if (ip->type != MINIOS_T_DIR) {
            iunlock(ip);
            iput(ip);
            return NULL;
        }
        if (nameiparent && *path == '\0') {
            memmove(name, elem, MINIOS_DIRSIZ);
            iunlock(ip);
            return ip;
        }
        struct inode* next = dirlookup(ip, elem, NULL);
        iunlock(ip);
        iput(ip);
        if (next == NULL) {
            return NULL;
        }
        ip = next;
    }
    if (nameiparent) {
        iput(ip);
        return NULL;
    }
    return ip;
}

struct inode* namei(char* path) {
    return namei_at(NULL, path);
}

struct inode* namei_at(struct inode* cwd, char* path) {
    char name[MINIOS_DIRSIZ];
    return namex(cwd, path, 0, name);
}

static struct inode* nameiparent_at(struct inode* cwd, char* path, char* name) {
    return namex(cwd, path, 1, name);
}

static int bad_link_name(char* name) {
    return name[0] == '\0' || namecmp(name, ".") == 0 || namecmp(name, "..") == 0;
}

static int dirlink(struct inode* dp, char* name, uint inum) {
    struct dirent de;
    struct inode* ip;
    uint off;

    if (bad_link_name(name)) {
        return -1;
    }
    ip = dirlookup(dp, name, NULL);
    if (ip != NULL) {
        iput(ip);
        return -1;
    }

    for (off = 0; off < dp->size; off = off + sizeof(de)) {
        if (readi(dp, (char*)&de, off, sizeof(de)) != sizeof(de)) {
            panic("[fs] dirlink read");
        }
        if (de.inum == 0) {
            break;
        }
    }

    memset(&de, 0, sizeof(de));
    de.inum = inum;
    memmove(de.name, name, MINIOS_DIRSIZ);
    if (writei(dp, (char*)&de, off, sizeof(de)) != sizeof(de)) {
        return -1;
    }
    return 0;
}

struct inode* fs_create(struct inode* cwd, char* path) {
    char name[MINIOS_DIRSIZ];
    struct inode* dp;
    struct inode* ip;

    dp = nameiparent_at(cwd, path, name);
    if (dp == NULL || bad_link_name(name)) {
        if (dp != NULL) {
            iput(dp);
        }
        return NULL;
    }

    ilock(dp);
    if (dp->type != MINIOS_T_DIR) {
        iunlock(dp);
        iput(dp);
        return NULL;
    }

    ip = dirlookup(dp, name, NULL);
    if (ip != NULL) {
        iput(ip);
        iunlock(dp);
        iput(dp);
        return NULL;
    }

    ip = ialloc(dp->dev, MINIOS_T_FILE);
    if (ip == NULL) {
        iunlock(dp);
        iput(dp);
        return NULL;
    }

    ilock(ip);
    ip->type = MINIOS_T_FILE;
    ip->major = 0;
    ip->minor = 0;
    ip->nlink = 1;
    ip->size = 0;
    memset((char*)ip->addrs, 0, sizeof(ip->addrs));
    iupdate(ip);
    iunlock(ip);

    if (dirlink(dp, name, ip->inum) < 0) {
        ilock(ip);
        ip->nlink = 0;
        iupdate(ip);
        iunlock(ip);
        iput(ip);
        iunlock(dp);
        iput(dp);
        return NULL;
    }

    iunlock(dp);
    iput(dp);
    return ip;
}

int fs_unlink(struct inode* cwd, char* path) {
    char name[MINIOS_DIRSIZ];
    struct inode* dp;
    struct inode* ip;
    struct dirent de;
    uint off;

    dp = nameiparent_at(cwd, path, name);
    if (dp == NULL || bad_link_name(name)) {
        if (dp != NULL) {
            iput(dp);
        }
        return -1;
    }

    ilock(dp);
    if (dp->type != MINIOS_T_DIR) {
        iunlock(dp);
        iput(dp);
        return -1;
    }

    ip = dirlookup(dp, name, &off);
    if (ip == NULL) {
        iunlock(dp);
        iput(dp);
        return -1;
    }

    ilock(ip);
    if (ip->type != MINIOS_T_FILE || ip->nlink < 1) {
        iunlock(ip);
        iput(ip);
        iunlock(dp);
        iput(dp);
        return -1;
    }

    memset(&de, 0, sizeof(de));
    if (writei(dp, (char*)&de, off, sizeof(de)) != sizeof(de)) {
        iunlock(ip);
        iput(ip);
        iunlock(dp);
        iput(dp);
        return -1;
    }

    ip->nlink = ip->nlink - 1;
    iupdate(ip);
    iunlock(ip);
    iput(ip);
    iunlock(dp);
    iput(dp);
    return 0;
}

int fs_read_path(char* path, char* dst, uint max) {
    struct inode* ip = namei(path);
    if (ip == NULL) {
        return -1;
    }

    ilock(ip);
    int n = readi(ip, dst, 0, max);
    iunlock(ip);
    iput(ip);
    return n;
}

int fs_getdents(struct inode* cwd, char* path, struct dirent* dst, int max) {
    struct inode* ip;
    int n;

    if (dst == NULL || max < 0) {
        return -1;
    }
    if (max == 0) {
        return 0;
    }

    ip = namei_at(cwd, path);
    if (ip == NULL) {
        return -1;
    }
    ilock(ip);
    if (ip->type != MINIOS_T_DIR) {
        iunlock(ip);
        iput(ip);
        return -1;
    }

    n = (int)(ip->size / sizeof(struct dirent));
    if (n > max) {
        n = max;
    }
    if (readi(ip, (char*)dst, 0, (uint)(n * (int)sizeof(struct dirent))) !=
        n * (int)sizeof(struct dirent)) {
        iunlock(ip);
        iput(ip);
        return -1;
    }

    iunlock(ip);
    iput(ip);
    return n;
}

static int prepend_component(char* dst, int max, char name[MINIOS_DIRSIZ]) {
    char tmp[128];
    int len = 0;
    int namelen = 0;

    if (max > (int)sizeof(tmp)) {
        return -1;
    }
    while (len < max && dst[len] != '\0') {
        len = len + 1;
    }
    if (len >= max) {
        return -1;
    }
    while (namelen < MINIOS_DIRSIZ && name[namelen] != '\0') {
        namelen = namelen + 1;
    }
    if (1 + namelen + len >= max) {
        return -1;
    }

    tmp[0] = '/';
    memmove(tmp + 1, name, namelen);
    memmove(tmp + 1 + namelen, dst, len + 1);
    memmove(dst, tmp, 1 + namelen + len + 1);
    return 0;
}

int fs_getcwd(struct inode* cwd, char* dst, int max) {
    struct inode* cur;
    int cur_inum;

    if (cwd == NULL || dst == NULL || max < 2) {
        return -1;
    }

    cur = idup(cwd);
    dst[0] = '\0';

    for (;;) {
        struct inode* parent;
        struct dirent de;
        int found = 0;

        ilock(cur);
        if (cur->type != MINIOS_T_DIR) {
            iunlock(cur);
            iput(cur);
            return -1;
        }
        cur_inum = cur->inum;
        iunlock(cur);

        if (cur_inum == MINIOS_ROOTINO) {
            if (dst[0] == '\0') {
                dst[0] = '/';
                dst[1] = '\0';
            }
            iput(cur);
            return 0;
        }

        ilock(cur);
        parent = dirlookup(cur, "..", NULL);
        iunlock(cur);
        if (parent == NULL) {
            iput(cur);
            return -1;
        }

        ilock(parent);
        if (parent->type != MINIOS_T_DIR) {
            iunlock(parent);
            iput(parent);
            iput(cur);
            return -1;
        }
        for (uint off = 0; off < parent->size; off = off + sizeof(de)) {
            if (readi(parent, (char*)&de, off, sizeof(de)) != sizeof(de)) {
                iunlock(parent);
                iput(parent);
                iput(cur);
                return -1;
            }
            if (de.inum == cur_inum && namecmp(de.name, ".") != 0 &&
                namecmp(de.name, "..") != 0) {
                found = 1;
                break;
            }
        }
        iunlock(parent);
        iput(cur);
        if (!found || prepend_component(dst, max, de.name) < 0) {
            iput(parent);
            return -1;
        }
        cur = parent;
    }
}
