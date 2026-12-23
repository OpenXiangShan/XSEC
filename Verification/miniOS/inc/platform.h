#ifndef MINIOS_PLATFORM_H_
#define MINIOS_PLATFORM_H_

#include "type.h"

void platform_init(void);
void platform_putchar(int ch);
int platform_getchar(void);
void platform_halt(int code);

#ifdef PLATFORM_SPIKE
void platform_htif_acquire(void);
void platform_htif_release(void);
void platform_htif_send_locked(uint64 dev, uint64 cmd, uint64 payload);
uint64 platform_htif_wait_response_locked(uint64 dev, uint64 cmd);
#endif

#endif  // MINIOS_PLATFORM_H_
