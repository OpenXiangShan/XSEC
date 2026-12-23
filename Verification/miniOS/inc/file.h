// open file abstraction of minios

#ifndef MINIOS_FILE_H_
#define MINIOS_FILE_H_

#include "type.h"
#include "fs.h"

struct pipe;

#define O_RDONLY 0x000
#define O_WRONLY 0x001
#define O_RDWR   0x002
#define O_CREATE 0x200

#define CONSOLE_DEV 1

enum file_type {
    FD_NONE,
    FD_INODE,
    FD_DEVICE,
    FD_PIPE,
};

struct file {
    enum file_type type;
    int ref;
    char readable;
    char writable;
    uint off;
    short major;
    struct inode* ip;
    struct pipe* pipe;
};

void fileinit(void);
struct file* filealloc(void);
struct file* filedup(struct file* f);
void fileclose(struct file* f);
int fileread(struct file* f, uint64 addr, int n);
int filewrite(struct file* f, uint64 addr, int n);

#endif  // MINIOS_FILE_H_
