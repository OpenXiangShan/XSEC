#ifndef MINIOS_USER_USER_H_
#define MINIOS_USER_USER_H_

#include "inc/fs.h"
#include "inc/syscall.h"

#define O_RDONLY 0x000
#define O_WRONLY 0x001
#define O_RDWR   0x002
#define O_CREATE 0x200

#define PROT_NONE  0x0
#define PROT_READ  0x1
#define PROT_WRITE 0x2
#define PROT_EXEC  0x4

#define MAP_SHARED    0x01
#define MAP_PRIVATE   0x02
#define MAP_FIXED     0x10
#define MAP_ANONYMOUS 0x20
#define MAP_ANON      MAP_ANONYMOUS
#define MAP_FAILED    ((void*)-1)

int fork(void);
void exit(int status);
int wait(int* status);
int read(int fd, void* buf, int n);
int kill(int pid);
void* sbrk(int n);
int exec(const char* path);
int execv(const char* path, char* const argv[]);
int open(const char* path, int flags);
int write(int fd, const void* buf, int n);
int close(int fd);
int dup(int fd);
int pipe(int fds[2]);
int getdents(const char* path, struct dirent* buf, int max);
int chdir(const char* path);
int getcwd(char* buf, int max);
int unlink(const char* path);
int getprocinfo(struct procinfo* info);
void* mmap(void* addr, unsigned long length, int prot, int flags, int fd, unsigned long offset);
int munmap(void* addr, unsigned long length);

int strlen(const char* s);
int strcmp(const char* a, const char* b);
void* memset(void* dst, int c, unsigned long n);
void* memmove(void* dst, const void* src, unsigned long n);

void puts(const char* s);
void putint(int n);
int printf(const char* fmt, ...);
int fprintf(int fd, const char* fmt, ...);
int sprintf(char* buf, const char* fmt, ...);
int snprintf(char* buf, unsigned long size, const char* fmt, ...);
void fail(const char* test, const char* msg);
void pass(const char* test);

void* malloc(unsigned long n);
void free(void* ptr);
void* calloc(unsigned long nmemb, unsigned long size);
void* realloc(void* ptr, unsigned long size);

#endif
