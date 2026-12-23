// header for minios trap handling, some functions might be called in other files

#ifndef MINIOS_TRAP_H_
#define MINIOS_TRAP_H_

// set up trapframe and control registers for a return to user process
void prepare_return(void);

// install the kernel trap vector on the current hart
void trapinithart(void);

void kerneltrap(void);
void usertrap(void);

#endif  // MINIOS_TRAP_H_
