#ifndef MINIOS_MEM_H_
#define MINIOS_MEM_H_

void* memset(void* dst, int c, uint64 n);
void* memmove(void* dst, const void* src, uint64 n);
char* safestrcpy(char* dst, const char* src, uint64 n);

#endif  // MINIOS_MEM_H_
