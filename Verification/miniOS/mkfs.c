#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define MINIOS_BSIZE 512
#define MINIOS_FSSIZE 1024
#define MINIOS_MAGIC 0x10203040
#define MINIOS_ROOTINO 1
#define MINIOS_NDIRECT 32
#define MINIOS_DIRSIZ 14
#define MINIOS_NINODES 64
#define MINIOS_T_DIR 1
#define MINIOS_T_FILE 2

typedef unsigned int uint;
typedef unsigned short ushort;
typedef unsigned char uchar;

struct superblock {
    uint magic;
    uint size;
    uint nblocks;
    uint ninodes;
    uint nlog;
    uint logstart;
    uint inodestart;
    uint bmapstart;
};

struct dinode {
    short type;
    short major;
    short minor;
    short nlink;
    uint size;
    uint addrs[MINIOS_NDIRECT];
};

struct dirent {
    ushort inum;
    char name[MINIOS_DIRSIZ];
};

#define IPB (MINIOS_BSIZE / sizeof(struct dinode))
#define BPB (MINIOS_BSIZE * 8)
#define IBLOCK(i, sb) ((i) / IPB + (sb).inodestart)
#define BBLOCK(b, sb) ((b) / BPB + (sb).bmapstart)

static struct superblock sb;
static int fsfd = -1;
static uint freeinode = 1;
static uint freeblock;

static void die(const char* msg) {
    perror(msg);
    exit(1);
}

static void read_exact_at(int fd, void* buf, size_t n, off_t off, const char* what) {
    char* p = (char*)buf;

    while (n > 0) {
        ssize_t r = pread(fd, p, n, off);
        if (r < 0) {
            die(what);
        }
        if (r == 0) {
            fprintf(stderr, "mkfs: short read: %s\n", what);
            exit(1);
        }
        p += r;
        off += r;
        n -= (size_t)r;
    }
}

static void write_exact_at(int fd, const void* buf, size_t n, off_t off, const char* what) {
    const char* p = (const char*)buf;

    while (n > 0) {
        ssize_t r = pwrite(fd, p, n, off);
        if (r < 0) {
            die(what);
        }
        if (r == 0) {
            fprintf(stderr, "mkfs: short write: %s\n", what);
            exit(1);
        }
        p += r;
        off += r;
        n -= (size_t)r;
    }
}

static void open_image(const char* image) {
    fsfd = open(image, O_CREAT | O_TRUNC | O_RDWR, 0666);
    if (fsfd < 0) {
        die(image);
    }
    if (ftruncate(fsfd, (off_t)MINIOS_FSSIZE * MINIOS_BSIZE) < 0) {
        die("truncate image");
    }
}

static void close_image(void) {
    if (fsfd >= 0) {
        if (fsync(fsfd) < 0) {
            die("sync image");
        }
        if (close(fsfd) < 0) {
            die("close image");
        }
        fsfd = -1;
    }
}

static void zero_image(void) {
    uchar zero[MINIOS_BSIZE];

    memset(zero, 0, sizeof(zero));
    for (uint sec = 0; sec < MINIOS_FSSIZE; sec = sec + 1) {
        write_exact_at(fsfd, zero, sizeof(zero), (off_t)sec * MINIOS_BSIZE, "zero image");
    }
}

static void wsect(uint sec, const void* buf) {
    if (sec >= MINIOS_FSSIZE) {
        fprintf(stderr, "mkfs: sector out of range: %u\n", sec);
        exit(1);
    }
    write_exact_at(fsfd, buf, MINIOS_BSIZE, (off_t)sec * MINIOS_BSIZE, "write sector");
}

static void rsect(uint sec, void* buf) {
    if (sec >= MINIOS_FSSIZE) {
        fprintf(stderr, "mkfs: sector out of range: %u\n", sec);
        exit(1);
    }
    read_exact_at(fsfd, buf, MINIOS_BSIZE, (off_t)sec * MINIOS_BSIZE, "read sector");
}

static uint ialloc(ushort type) {
    uint inum = freeinode++;
    uchar buf[MINIOS_BSIZE];
    struct dinode* dip;

    rsect(IBLOCK(inum, sb), buf);
    dip = ((struct dinode*)buf) + (inum % IPB);
    memset(dip, 0, sizeof(*dip));
    dip->type = type;
    dip->nlink = 1;
    wsect(IBLOCK(inum, sb), buf);
    return inum;
}

static void winode(uint inum, struct dinode* ip) {
    uchar buf[MINIOS_BSIZE];
    struct dinode* dip;

    rsect(IBLOCK(inum, sb), buf);
    dip = ((struct dinode*)buf) + (inum % IPB);
    *dip = *ip;
    wsect(IBLOCK(inum, sb), buf);
}

static void rinode(uint inum, struct dinode* ip) {
    uchar buf[MINIOS_BSIZE];
    struct dinode* dip;

    rsect(IBLOCK(inum, sb), buf);
    dip = ((struct dinode*)buf) + (inum % IPB);
    *ip = *dip;
}

static uint balloc(void) {
    if (freeblock >= MINIOS_FSSIZE) {
        fprintf(stderr, "mkfs: out of blocks\n");
        exit(1);
    }
    return freeblock++;
}

static void iappend(uint inum, const void* xp, uint n) {
    const uchar* p = (const uchar*)xp;
    struct dinode din;
    uchar buf[MINIOS_BSIZE];

    rinode(inum, &din);
    uint off = din.size;

    while (n > 0) {
        uint fbn = off / MINIOS_BSIZE;
        if (fbn >= MINIOS_NDIRECT) {
            fprintf(stderr, "mkfs: file too large\n");
            exit(1);
        }
        if (din.addrs[fbn] == 0) {
            din.addrs[fbn] = balloc();
        }

        uint n1 = MINIOS_BSIZE - (off % MINIOS_BSIZE);
        if (n1 > n) {
            n1 = n;
        }

        rsect(din.addrs[fbn], buf);
        memcpy(buf + (off % MINIOS_BSIZE), p, n1);
        wsect(din.addrs[fbn], buf);

        n -= n1;
        off += n1;
        p += n1;
    }

    din.size = off;
    winode(inum, &din);
}

static void add_dirent(uint dirino, ushort inum, const char* name) {
    struct dirent de;
    memset(&de, 0, sizeof(de));
    de.inum = inum;
    for (int i = 0; i < MINIOS_DIRSIZ && name[i] != '\0'; i = i + 1) {
        de.name[i] = name[i];
    }
    iappend(dirino, &de, sizeof(de));
}

static int dirent_namecmp(const char* a, const char* b) {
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

static uint dir_lookup(uint dirino, const char* name) {
    struct dinode din;
    struct dirent de;
    uchar buf[MINIOS_BSIZE];

    rinode(dirino, &din);
    for (uint off = 0; off < din.size; off = off + sizeof(de)) {
        uint blockno = din.addrs[off / MINIOS_BSIZE];
        if (blockno == 0) {
            continue;
        }
        rsect(blockno, buf);
        memcpy(&de, buf + (off % MINIOS_BSIZE), sizeof(de));
        if (de.inum != 0 && dirent_namecmp(de.name, name) == 0) {
            return de.inum;
        }
    }
    return 0;
}

static uint add_dir(uint parent, const char* name) {
    uint existing = dir_lookup(parent, name);
    if (existing != 0) {
        return existing;
    }

    uint inum = ialloc(MINIOS_T_DIR);
    add_dirent(inum, inum, ".");
    add_dirent(inum, parent, "..");
    add_dirent(parent, inum, name);
    return inum;
}

static void mark_bitmap(void) {
    uchar buf[MINIOS_BSIZE];
    memset(buf, 0, sizeof(buf));
    for (uint i = 0; i < freeblock; i = i + 1) {
        buf[i / 8] |= 1 << (i % 8);
    }
    wsect(sb.bmapstart, buf);
}

static const char* image_path(const char* path) {
    const char user_prefix[] = "user/";
    const char user_component[] = "/user/";
    size_t user_prefix_len = sizeof(user_prefix) - 1;
    const char* p;

    if (strncmp(path, user_prefix, user_prefix_len) == 0) {
        return path + user_prefix_len;
    }
    while (path[0] == '.' && path[1] == '/') {
        path += 2;
    }
    p = strstr(path, user_component);
    if (p != NULL) {
        return p + sizeof(user_component) - 1;
    }
    return path;
}

static void split_component(const char** pathp, char* name) {
    const char* path = *pathp;
    int len = 0;
    int copylen;

    while (*path == '/') {
        path++;
    }
    while (path[len] != '\0' && path[len] != '/') {
        len = len + 1;
    }
    copylen = len;
    if (copylen >= MINIOS_DIRSIZ) {
        copylen = MINIOS_DIRSIZ;
    }
    memset(name, 0, MINIOS_DIRSIZ);
    memcpy(name, path, copylen);
    path += len;
    while (*path == '/') {
        path++;
    }
    *pathp = path;
}

static void add_host_file(uint root, const char* path) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        die(path);
    }

    uint inum = ialloc(MINIOS_T_FILE);
    uchar buf[MINIOS_BSIZE];
    for (;;) {
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n < 0) {
            die(path);
        }
        if (n == 0) {
            break;
        }
        iappend(inum, buf, (uint)n);
    }
    close(fd);
    const char* ipath = image_path(path);
    const char* p = ipath;
    char name[MINIOS_DIRSIZ];
    uint dir = root;

    while (*p != '\0') {
        split_component(&p, name);
        if (*p == '\0') {
            break;
        }
        dir = add_dir(dir, name);
    }
    if (name[0] == '\0') {
        fprintf(stderr, "mkfs: empty image path for %s\n", path);
        exit(1);
    }
    add_dirent(dir, inum, name);
}

int main(int argc, char** argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: mkfs image [files...]\n");
        return 1;
    }

    open_image(argv[1]);
    zero_image();

    uint ninodeblocks = MINIOS_NINODES / IPB + 1;
    uint nbitmap = MINIOS_FSSIZE / BPB + 1;
    uint nmeta = 2 + ninodeblocks + nbitmap;

    sb.magic = MINIOS_MAGIC;
    sb.size = MINIOS_FSSIZE;
    sb.nblocks = MINIOS_FSSIZE - nmeta;
    sb.ninodes = MINIOS_NINODES;
    sb.nlog = 0;
    sb.logstart = 2;
    sb.inodestart = 2;
    sb.bmapstart = 2 + ninodeblocks;
    freeblock = nmeta;

    uchar block[MINIOS_BSIZE];
    memset(block, 0, sizeof(block));
    memcpy(block, &sb, sizeof(sb));
    wsect(1, block);

    uint root = ialloc(MINIOS_T_DIR);
    if (root != MINIOS_ROOTINO) {
        fprintf(stderr, "mkfs: root inode mismatch\n");
        exit(1);
    }
    add_dirent(root, root, ".");
    add_dirent(root, root, "..");

    const char hello[] = "hello from minios fs\n";
    uint hello_ino = ialloc(MINIOS_T_FILE);
    iappend(hello_ino, hello, sizeof(hello) - 1);
    add_dirent(root, hello_ino, "hello.txt");

    const char readme[] = "MiniOS initial filesystem image\n";
    uint readme_ino = ialloc(MINIOS_T_FILE);
    iappend(readme_ino, readme, sizeof(readme) - 1);
    add_dirent(root, readme_ino, "README");

    for (int i = 2; i < argc; i++) {
        add_host_file(root, argv[i]);
    }

    mark_bitmap();
    close_image();
    return 0;
}
