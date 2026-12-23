#ifndef MINIOS_PIPE_H_
#define MINIOS_PIPE_H_

#include "type.h"

struct file;
struct pipe;

int pipealloc(struct file** rf, struct file** wf);
void pipeclose(struct pipe* pi, int writable);
int piperead(struct pipe* pi, uint64 addr, int n);
int pipewrite(struct pipe* pi, uint64 addr, int n);

#endif  // MINIOS_PIPE_H_
