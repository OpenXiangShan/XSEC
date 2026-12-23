#ifndef MINIOS_KPRINTF_H_
#define MINIOS_KPRINTF_H_

void kprintf_init(void);
void kprintf(char* fmt, ...);
void kprintf_unlocked(char* fmt, ...);
void panic(char* msg);

#endif  // MINIOS_KPRINTF_H_
