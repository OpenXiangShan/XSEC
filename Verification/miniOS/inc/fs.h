// file system support for minios, this header file will be used by mkfs

#ifndef MINIOS_FS_H_
#define MINIOS_FS_H_

#include "type.h"
#include "sleeplock.h"

#define MINIOS_BSIZE 512
#define MINIOS_FSSIZE 1024
#define MINIOS_MAGIC 0x10203040
#define MINIOS_ROOTINO 1
#define MINIOS_NDIRECT 32
#define MINIOS_DIRSIZ 14

#define MINIOS_T_UNUSED 0
#define MINIOS_T_DIR 1
#define MINIOS_T_FILE 2

#define MINIOS_IPB (MINIOS_BSIZE / sizeof(struct dinode))
#define MINIOS_BPB (MINIOS_BSIZE * 8)

#define MINIOS_IBLOCK(i, sb) ((i) / MINIOS_IPB + (sb).inodestart)
#define MINIOS_BBLOCK(b, sb) ((b) / MINIOS_BPB + (sb).bmapstart)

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

struct dirent {
    ushort inum;
    char name[MINIOS_DIRSIZ];
};

struct dinode {
    short type;
    short major;
    short minor;
    short nlink;
    uint size;
    uint addrs[MINIOS_NDIRECT];
};

struct inode {
    uint dev;
    uint inum;
    int ref;
    int valid;
    struct sleeplock lock;
    short type;
    short major;
    short minor;
    short nlink;
    uint size;
    uint addrs[MINIOS_NDIRECT];
};

void fsinit(uint dev);
struct inode* iget(uint dev, uint inum);
void ilock(struct inode* ip);
void iunlock(struct inode* ip);
void iput(struct inode* ip);
int readi(struct inode* ip, char* dst, uint off, uint n);
int writei(struct inode* ip, char* src, uint off, uint n);
struct inode* idup(struct inode* ip);
struct inode* namei(char* path);
struct inode* namei_at(struct inode* cwd, char* path);
int fs_read_path(char* path, char* dst, uint max);
int fs_getdents(struct inode* cwd, char* path, struct dirent* dst, int max);
int fs_getcwd(struct inode* cwd, char* dst, int max);
struct inode* fs_create(struct inode* cwd, char* path);
int fs_unlink(struct inode* cwd, char* path);

#endif  // MINIOS_FS_H_
