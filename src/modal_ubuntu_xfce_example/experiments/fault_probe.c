/*
 * fault_probe.c: what does the kernel (or gVisor) put in signal frames?
 *
 * Triggers the faults Wine relies on and prints, for each one, the signal,
 * si_code, si_addr, the trap number and error code from the ucontext, and
 * whether the handler ran on the alternate signal stack. Compare with the
 * "expect" column, which is what native Linux on x86_64 reports.
 *
 * Build: gcc -O0 -o fault_probe fault_probe.c
 */
#define _GNU_SOURCE
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <ucontext.h>
#include <unistd.h>

static sigjmp_buf jb;
static volatile int got_signal;
static siginfo_t last_info;
static long long last_trapno, last_err, last_rip;
static void *last_sp;
static int last_fpregs_ok;

static char *altstack;
static size_t altstack_size = 1 << 16;

static void handler(int sig, siginfo_t *info, void *uctx) {
    ucontext_t *uc = (ucontext_t *)uctx;
    int local;
    got_signal = sig;
    last_info = *info;
    last_trapno = uc->uc_mcontext.gregs[REG_TRAPNO];
    last_err = uc->uc_mcontext.gregs[REG_ERR];
    last_rip = uc->uc_mcontext.gregs[REG_RIP];
    last_fpregs_ok = uc->uc_mcontext.fpregs != NULL;
    last_sp = &local;
    siglongjmp(jb, 1);
}

static void install(int use_altstack) {
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = handler;
    sa.sa_flags = SA_SIGINFO | SA_NODEFER | (use_altstack ? SA_ONSTACK : 0);
    sigemptyset(&sa.sa_mask);
    int sigs[] = {SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGTRAP};
    for (unsigned i = 0; i < sizeof(sigs) / sizeof(sigs[0]); i++)
        sigaction(sigs[i], &sa, NULL);
}

static const char *signame(int s) {
    switch (s) {
    case SIGSEGV: return "SIGSEGV";
    case SIGBUS:  return "SIGBUS";
    case SIGILL:  return "SIGILL";
    case SIGFPE:  return "SIGFPE";
    case SIGTRAP: return "SIGTRAP";
    default:      return "?";
    }
}

static const char *codename(int sig, int code) {
    if (code == SI_KERNEL) return "SI_KERNEL";
    if (sig == SIGSEGV && code == SEGV_MAPERR) return "SEGV_MAPERR";
    if (sig == SIGSEGV && code == SEGV_ACCERR) return "SEGV_ACCERR";
    if (sig == SIGILL && code == ILL_ILLOPN) return "ILL_ILLOPN";
    if (sig == SIGILL && code == ILL_PRVOPC) return "ILL_PRVOPC";
    if (sig == SIGFPE && code == FPE_INTDIV) return "FPE_INTDIV";
    if (sig == SIGTRAP && code == TRAP_BRKPT) return "TRAP_BRKPT";
    static char buf[16];
    snprintf(buf, sizeof(buf), "%d", code);
    return buf;
}

/* ---- the faults ---- */
static char *ro_page, *none_page, *data_page;
static volatile int zero = 0;

static void t_write_readonly(void) { ro_page[8] = 1; }
static void t_read_none(void)      { volatile char c = none_page[8]; (void)c; }
static void t_write_none(void)     { none_page[8] = 1; }
static void t_read_unmapped(void)  { volatile char c = *(volatile char *)0x10; (void)c; }
static void t_exec_data(void)      { ((void (*)(void))data_page)(); }
static void t_privileged(void)     { __asm__ volatile("hlt"); }
static void t_ud2(void)            { __asm__ volatile("ud2"); }
static void t_int3(void)           { __asm__ volatile("int3"); }
static void t_divide(void)         { volatile int x = 1 / zero; (void)x; }

struct test {
    const char *name;
    void (*fn)(void);
    const char *expect;
    void *addr_hint;
};

static void run(const struct test *t, int use_altstack) {
    got_signal = 0;
    if (sigsetjmp(jb, 1) == 0) {
        t->fn();
        printf("  %-18s  (no signal)\n", t->name);
        return;
    }
    int on_alt = (char *)last_sp >= altstack && (char *)last_sp < altstack + altstack_size;
    printf("  %-18s %-7s %-11s addr=%-14p trapno=%-2lld err=0x%-3llx %s fpregs=%s | expect: %s\n",
           t->name, signame(got_signal), codename(got_signal, last_info.si_code),
           last_info.si_addr, last_trapno, last_err,
           use_altstack ? (on_alt ? "altstack=yes" : "altstack=NO!") : "            ",
           last_fpregs_ok ? "ok" : "NULL", t->expect);
}

int main(void) {
    long pg = sysconf(_SC_PAGESIZE);
    ro_page   = mmap(NULL, pg, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    none_page = mmap(NULL, pg, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    data_page = mmap(NULL, pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    data_page[0] = (char)0xc3; /* ret, if it ever executes */

    altstack = malloc(altstack_size);
    stack_t ss = {.ss_sp = altstack, .ss_size = altstack_size, .ss_flags = 0};
    sigaltstack(&ss, NULL);

    struct test tests[] = {
        {"write read-only",   t_write_readonly, "SIGSEGV SEGV_ACCERR trapno=14 err=0x7",  ro_page},
        {"read PROT_NONE",    t_read_none,      "SIGSEGV SEGV_ACCERR trapno=14 err=0x5",  none_page},
        {"write PROT_NONE",   t_write_none,     "SIGSEGV SEGV_ACCERR trapno=14 err=0x7",  none_page},
        {"read unmapped",     t_read_unmapped,  "SIGSEGV SEGV_MAPERR trapno=14 err=0x4",  NULL},
        {"exec data page",    t_exec_data,      "SIGSEGV SEGV_ACCERR trapno=14 err=0x15", data_page},
        {"privileged (hlt)",  t_privileged,     "SIGSEGV SI_KERNEL trapno=13 err=0x0",    NULL},
        {"ud2",               t_ud2,            "SIGILL ILL_ILLOPN trapno=6",             NULL},
        {"int3",              t_int3,           "SIGTRAP SI_KERNEL trapno=3",             NULL},
        {"divide by zero",    t_divide,         "SIGFPE FPE_INTDIV trapno=0",             NULL},
    };
    int n = sizeof(tests) / sizeof(tests[0]);

    printf("pages: read-only=%p none=%p data=%p\n", ro_page, none_page, data_page);
    for (int alt = 0; alt <= 1; alt++) {
        printf("\n== handler on %s stack ==\n", alt ? "ALTERNATE (like Wine)" : "normal");
        install(alt);
        for (int i = 0; i < n; i++) run(&tests[i], alt);
    }
    return 0;
}