/*
 * seccomp_probe.c: can a seccomp filter stand in for syscall user dispatch?
 *
 * Wine needs to intercept raw `syscall` instructions executed by Windows code
 * (anti-tamper layers do this), without touching syscalls made by Wine's own
 * Linux libraries. Kernels with syscall user dispatch do this natively; gVisor
 * doesn't. Older Proton used a seccomp filter instead: trap (SIGSYS) syscalls
 * whose instruction pointer lies in Windows code, emulate them in the handler.
 *
 * This probe checks every piece that approach needs:
 *   1. the filter installs, including across existing threads (TSYNC)
 *   2. a raw syscall from a chosen code page raises SIGSYS (SYS_SECCOMP)
 *   3. siginfo reports the syscall number, arch and call address correctly
 *   4. the ucontext has the caller's registers (rax, r10, rdx, rip)
 *   5. the handler can set the return value in rax and resume
 *   6. syscalls from everywhere else (libc) are untouched
 *   7. it works on a thread that existed before the filter was installed
 *   8. how much each trapped syscall costs
 *
 * Build: gcc -O2 -pthread -o seccomp_probe seccomp_probe.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <pthread.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

#define MAGIC_RET 0x12345678L

static unsigned char *page;
static long (*win_stub)(void);

static volatile long traps;
static volatile long t_nr, t_rax, t_r10, t_rdx;
static volatile unsigned long t_rip;
static void *volatile t_call_addr;
static volatile int t_code;
static volatile unsigned int t_arch;

static void sigsys_handler(int sig, siginfo_t *si, void *ctx) {
    ucontext_t *uc = (ucontext_t *)ctx;
    (void)sig;
    traps++;
    t_nr = si->si_syscall;
    t_call_addr = si->si_call_addr;
    t_code = si->si_code;
    t_arch = si->si_arch;
    t_rax = uc->uc_mcontext.gregs[REG_RAX];
    t_r10 = uc->uc_mcontext.gregs[REG_R10];
    t_rdx = uc->uc_mcontext.gregs[REG_RDX];
    t_rip = uc->uc_mcontext.gregs[REG_RIP];
    uc->uc_mcontext.gregs[REG_RAX] = MAGIC_RET; /* "emulated" return value */
}

/* Windows-style raw syscall: args in r10/rdx, number in eax. */
static const unsigned char stub_code[] = {
    0x49, 0xc7, 0xc2, 0x11, 0x00, 0x00, 0x00, /* mov r10, 0x11 */
    0x48, 0xc7, 0xc2, 0x22, 0x00, 0x00, 0x00, /* mov rdx, 0x22 */
    0xb8, 0x36, 0x00, 0x00, 0x00,             /* mov eax, 0x36 */
    0x0f, 0x05,                               /* syscall       */
    0xc3,                                     /* ret           */
};

static int install_filter(int *tsync_ok) {
    uint64_t lo64 = (uint64_t)(uintptr_t)page;
    uint32_t hi = (uint32_t)(lo64 >> 32), lo = (uint32_t)lo64;
    struct sock_filter f[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, instruction_pointer) + 4),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, hi, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, instruction_pointer)),
        BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, lo, 0, 2),
        BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, lo + 4096, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRAP),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog prog = {.len = sizeof(f) / sizeof(f[0]), .filter = f};

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0)
        printf("  PR_SET_NO_NEW_PRIVS failed: %s\n", strerror(errno));

    if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, &prog) == 0) {
        *tsync_ok = 1;
        return 0;
    }
    printf("  seccomp(TSYNC) failed: %s; retrying without TSYNC\n", strerror(errno));
    *tsync_ok = 0;
    if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) == 0) return 0;
    printf("  seccomp() failed: %s\n", strerror(errno));
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog, 0, 0) == 0) return 0;
    printf("  prctl(PR_SET_SECCOMP) failed: %s\n", strerror(errno));
    return -1;
}

static void report(const char *label, long ret, long traps_before) {
    uintptr_t sys_insn = (uintptr_t)page + 19; /* offset of the syscall insn */
    printf("%s\n", label);
    printf("  trapped:        %s (traps %ld -> %ld)\n", traps > traps_before ? "YES" : "no", traps_before, traps);
    printf("  return value:   0x%lx  %s\n", ret, ret == MAGIC_RET ? "(handler's value, resumed OK)" : "(NOT the handler's value)");
    printf("  si_code:        %d  (expect %d = SYS_SECCOMP)\n", t_code, 1);
    printf("  si_arch:        0x%x  (expect 0x%x)\n", t_arch, AUDIT_ARCH_X86_64);
    printf("  si_syscall:     0x%lx  (expect 0x36)\n", t_nr);
    printf("  si_call_addr:   page+0x%lx  (expect page+0x%lx, just after syscall)\n",
           (long)((uintptr_t)t_call_addr - (uintptr_t)page), (long)(sys_insn + 2 - (uintptr_t)page));
    printf("  ctx rip:        page+0x%lx\n", (long)(t_rip - (uintptr_t)page));
    printf("  ctx rax:        0x%lx  (0x36, or -ENOSYS=0x%lx)\n", t_rax, (long)-ENOSYS);
    printf("  ctx r10 / rdx:  0x%lx / 0x%lx  (expect 0x11 / 0x22)\n", t_r10, t_rdx);
}

static volatile int go_thread;
static volatile long thread_ret;
static void *thread_fn(void *arg) {
    (void)arg;
    while (!go_thread) usleep(1000);
    thread_ret = win_stub();
    return NULL;
}

static double now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e6 + ts.tv_nsec / 1e3;
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);

    page = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    memcpy(page, stub_code, sizeof(stub_code));
    if (mprotect(page, 4096, PROT_READ | PROT_EXEC) != 0) {
        printf("mprotect RX failed: %s\n", strerror(errno));
        return 1;
    }
    win_stub = (long (*)(void))page;
    printf("stub page at %p\n", (void *)page);

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = sigsys_handler;
    sa.sa_flags = SA_SIGINFO;
    sigaction(SIGSYS, &sa, NULL);

    /* A thread that exists BEFORE the filter: only covered via TSYNC. */
    pthread_t th;
    pthread_create(&th, NULL, thread_fn, NULL);

    printf("\n[1] installing filter (trap syscalls from the stub page only)\n");
    int tsync = 0;
    if (install_filter(&tsync) != 0) {
        printf("RESULT: seccomp filters unavailable -> approach not viable\n");
        return 1;
    }
    printf("  installed, TSYNC %s\n", tsync ? "ok" : "NOT available");

    long before = traps;
    long r = win_stub();
    report("\n[2-5] raw syscall from the stub page (main thread)", r, before);

    printf("\n[6] normal libc syscalls still untouched: ");
    before = traps;
    pid_t p = getpid();
    long w = write(1, "write() ok, ", 12);
    printf("getpid()=%d, traps %ld -> %ld %s\n", p, before, traps, traps == before ? "(good)" : "(BAD: libc trapped)");
    (void)w;

    before = traps;
    go_thread = 1;
    pthread_join(th, NULL);
    report("\n[7] raw syscall on a thread created before the filter", thread_ret, before);

    printf("\n[8] cost\n");
    int n = 20000;
    double t0 = now_us();
    for (int i = 0; i < n; i++) win_stub();
    double t1 = now_us();
    for (int i = 0; i < n; i++) syscall(SYS_getppid);
    double t2 = now_us();
    printf("  trapped raw syscall: %.2f us each\n", (t1 - t0) / n);
    printf("  plain getppid():     %.2f us each\n", (t2 - t1) / n);
    return 0;
}