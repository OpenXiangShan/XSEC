// Configure pramaters for minios here, can be replaced by compile time
// definitions if needed

#ifndef MINIOS_PARAMS_H_
#define MINIOS_PARAMS_H_

#ifndef NSCHEDCPU
#define NSCHEDCPU 2         // How many CPUs actively run the scheduler
#endif

#ifndef NPROC
#define NPROC 512          // How many processes are here to run on all CPUs
#endif

#ifndef NINODE
#define NINODE 128         // How many active in-memory inodes are cached
#endif

#ifndef NFILE
#define NFILE 1024         // How many open files system-wide
#endif

#ifndef NOFILE
#define NOFILE 16          // How many file descriptors a process can have
#endif

#ifndef PROC_NAME_LEN
#define PROC_NAME_LEN 16   // how long the process name string is
#endif

#ifndef USTACK_PAGES
#define USTACK_PAGES 10    // max user stack size per process
#endif

// configure which paging scheme we are using, MUST SELECT EXACT ONE!!!
#if !defined(CONFIG_USE_SV39) && !defined(CONFIG_USE_SV48) && !defined(CONFIG_USE_SV57)
#define CONFIG_USE_SV39
#endif
#if (defined(CONFIG_USE_SV39) + defined(CONFIG_USE_SV48) + defined(CONFIG_USE_SV57)) != 1
#error "Select exactly one of CONFIG_USE_SV39, CONFIG_USE_SV48, or CONFIG_USE_SV57"
#endif
// #define CONFIG_USE_SV48
// #define CONFIG_USE_SV57

#endif  // MINIOS_PARAMS_H_
