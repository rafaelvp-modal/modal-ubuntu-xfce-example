/*
 * trapfix.so: LD_PRELOAD shim that restores the x86 trap number and page-fault
 * error code in signal frames, for sandboxes (gVisor) that leave both at 0.
 *
 * Wine decides how to handle a fault from REG_TRAPNO / REG_ERR in the signal
 * context (page fault, stack guard page, write watch, execute fault...). With
 * both zero it treats every fault as unexpected and crashes or spins.
 *
 * This shim intercepts sigaction() for SIGSEGV, SIGBUS, SIGILL and SIGTRAP and
 * installs a wrapper that reconstructs the two fields from what the sandbox
 * does provide (signal, si_code, si_addr, RIP), then calls the real handler.
 *
 * Part 2, syscall user dispatch emulation (Wine processes only):
 * Windows code that executes a raw `syscall` (anti-tamper layers do) needs
 * the kernel's syscall user dispatch so Wine can catch it. gVisor lacks it.
 * Instead we install a seccomp filter that raises SIGSYS for syscalls whose
 * instruction pointer is outside the address ranges where Linux code lives.
 * Wine's own SIGSYS handler then routes the call to its syscall dispatcher,
 * exactly as it would with syscall user dispatch.
 *   TRAPFIX_SUD=0              disable this part
 *   TRAPFIX_SUD_RANGES=a-b,... Linux code ranges as hex values of (ip >> 32);
 *                              default 2a00-2c00,5500-5800 (gVisor layout)
 *
 * Build:  gcc -O2 -shared -fPIC -o trapfix.so trapfix.c -ldl
 * Use:    LD_PRELOAD=/path/trapfix.so <program>      (TRAPFIX_DEBUG=1 to log)
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <ucontext.h>
#include <unistd.h>

#define MAXSIG 65
#define PF_PRESENT 0x1
#define PF_WRITE   0x2
#define PF_USER    0x4
#define PF_INSTR   0x10

typedef void (*sa_fn)(int, siginfo_t *, void *);
typedef int (*sigaction_fn)(int, const struct sigaction *, struct sigaction *);

static sigaction_fn real_sigaction;
static sa_fn volatile orig_handler[MAXSIG];
static int debug;

/* ---- async-signal-safe logging ---- */
static void say(const char *s) {
    if (debug) {
        ssize_t r = write(2, s, strlen(s));
        (void)r;
    }
}
static void say_num(long v) {
    char buf[24];
    int i = sizeof(buf);
    buf[--i] = 0;
    if (v == 0) buf[--i] = '0';
    while (v > 0 && i > 0) { buf[--i] = '0' + v % 10; v /= 10; }
    say(&buf[i]);
}

/* ---- part 2: seccomp-based syscall user dispatch emulation ---- */

#define MAX_RANGES 8

static int is_wine_process(void) {
    char path[512];
    ssize_t n = readlink("/proc/self/exe", path, sizeof(path) - 1);
    if (n <= 0) return 0;
    path[n] = 0;
    const char *base = strrchr(path, '/');
    base = base ? base + 1 : path;
    int yes = !strcmp(base, "wine") || !strcmp(base, "wine64") ||
              !strcmp(base, "wine-preloader") || !strcmp(base, "wine64-preloader");
    if (debug)
        fprintf(stderr, "trapfix: pid %d exe %s -> %s\n", getpid(), path,
                yes ? "wine process, installing SUD filter" : "not wine, no SUD filter");
    return yes;
}

static int parse_ranges(uint32_t lo[], uint32_t hi[]) {
    const char *s = getenv("TRAPFIX_SUD_RANGES");
    if (!s || !*s) s = "2a00-2c00,5500-5800";
    int n = 0;
    while (*s && n < MAX_RANGES) {
        char *end;
        unsigned long a = strtoul(s, &end, 16);
        if (*end != '-') break;
        unsigned long b = strtoul(end + 1, &end, 16);
        lo[n] = (uint32_t)a;
        hi[n] = (uint32_t)b;
        n++;
        if (*end != ',') break;
        s = end + 1;
    }
    return n;
}

/* Warn about executable Linux mappings that fall outside the allowed ranges. */
static void check_maps(const uint32_t lo[], const uint32_t hi[], int n) {
    if (!debug) return;
    FILE *f = fopen("/proc/self/maps", "r");
    if (!f) return;
    char line[600];
    while (fgets(line, sizeof(line), f)) {
        unsigned long start;
        char perms[8] = {0}, name[400] = {0};
        if (sscanf(line, "%lx-%*x %7s %*s %*s %*s %399[^\n]", &start, perms, name) < 2) continue;
        if (perms[2] != 'x') continue;
        if (!strstr(name, ".so") && name[0] != '[' && !strstr(name, "wine")) continue;
        if (strstr(name, "[vsyscall]")) continue; /* legacy page, never executes syscall */
        uint32_t h = (uint32_t)(start >> 32);
        int ok = 0;
        for (int i = 0; i < n; i++) if (h >= lo[i] && h < hi[i]) ok = 1;
        if (!ok) fprintf(stderr, "trapfix: WARNING linux code outside SUD ranges: %s", line);
    }
    fclose(f);
}

static void install_sud_filter(void) {
    uint32_t lo[MAX_RANGES], hi[MAX_RANGES];
    int n = parse_ranges(lo, hi);
    if (n == 0) return;

    /* Layout: [0] ld arch  [1] jeq x86_64  [2] ld ip>>32  then 2 jumps per range,
     * then [TRAP] and [ALLOW]. */
    struct sock_filter f[3 + 2 * MAX_RANGES + 2];
    int k = 0;
    int trap_idx = 3 + 2 * n, allow_idx = trap_idx + 1;

    f[k++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch));
    f[k] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 0, allow_idx - (k + 1));
    k++;
    f[k++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                                          offsetof(struct seccomp_data, instruction_pointer) + 4);
    for (int i = 0; i < n; i++) {
        int next = (i + 1 < n) ? 3 + 2 * (i + 1) : trap_idx;
        /* ip_hi >= lo ? check hi : next range */
        f[k] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, lo[i], 0, next - (k + 1));
        k++;
        /* ip_hi >= hi ? next range : allow (inside a Linux range) */
        f[k] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, hi[i], next - (k + 1), allow_idx - (k + 1));
        k++;
    }
    f[k++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRAP);
    f[k++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW);

    struct sock_fprog prog = {.len = (unsigned short)k, .filter = f};
    prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
    if (syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, &prog) != 0 &&
        syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &prog) != 0) {
        if (debug) fprintf(stderr, "trapfix: seccomp SUD emulation FAILED: %s\n", strerror(errno));
        return;
    }
    if (debug) {
        fprintf(stderr, "trapfix: seccomp SUD emulation on in pid %d, linux ranges:", getpid());
        for (int i = 0; i < n; i++) fprintf(stderr, " %x-%x", lo[i], hi[i]);
        fprintf(stderr, "\n");
    }
    check_maps(lo, hi, n);
}

__attribute__((constructor)) static void init(void) {
    debug = getenv("TRAPFIX_DEBUG") != NULL;
    real_sigaction = (sigaction_fn)dlsym(RTLD_NEXT, "sigaction");
    const char *sud = getenv("TRAPFIX_SUD");
    if ((!sud || strcmp(sud, "0") != 0) && is_wine_process())
        install_sud_filter();
}

/* Is addr readable right now? (signal-safe; never faults) */
static int readable(const void *addr) {
    char b;
    struct iovec local = {&b, 1}, remote = {(void *)addr, 1};
    long r = syscall(SYS_process_vm_readv, getpid(), &local, 1, &remote, 1, 0);
    if (r == 1) return 1;
    if (r < 0 && errno == EFAULT) return 0;
    /* Fallback if process_vm_readv isn't available: write() returns EFAULT
     * when the source buffer is unreadable. */
    int p[2];
    if (pipe(p) != 0) return 0;
    ssize_t w = write(p[1], addr, 1);
    close(p[0]);
    close(p[1]);
    return w == 1;
}

static void fixup(int sig, siginfo_t *info, ucontext_t *uc) {
    greg_t *g = uc->uc_mcontext.gregs;
    if (g[REG_TRAPNO] != 0 || g[REG_ERR] != 0) return; /* already filled in */
    if (info->si_code <= 0) return;                     /* raise()/kill(): no trap */

    switch (sig) {
    case SIGSEGV:
        if (info->si_code == SEGV_MAPERR || info->si_code == SEGV_ACCERR) {
            long err = PF_USER;
            if (info->si_code == SEGV_ACCERR) err |= PF_PRESENT;
            if ((uintptr_t)info->si_addr == (uintptr_t)g[REG_RIP])
                err |= PF_INSTR;                        /* fault fetching code */
            else if (info->si_code == SEGV_ACCERR && readable(info->si_addr))
                err |= PF_WRITE;                        /* readable page => write */
            g[REG_TRAPNO] = 14;                         /* page fault */
            g[REG_ERR] = err;
        } else {
            g[REG_TRAPNO] = 13;                         /* general protection */
        }
        break;
    case SIGTRAP:
        g[REG_TRAPNO] = (info->si_code == TRAP_TRACE) ? 1 : 3; /* single-step : int3 */
        break;
    case SIGILL:
        g[REG_TRAPNO] = 6;                              /* invalid opcode */
        break;
    case SIGBUS:
        g[REG_TRAPNO] = (info->si_code == BUS_ADRALN) ? 17 : 14;
        break;
    }
}

static void wrapper(int sig, siginfo_t *info, void *ctx) {
    int saved = errno;
    fixup(sig, info, (ucontext_t *)ctx);
    errno = saved;
    sa_fn h = orig_handler[sig];
    if (h) h(sig, info, ctx);
}

static int is_fault_signal(int sig) {
    return sig == SIGSEGV || sig == SIGBUS || sig == SIGILL || sig == SIGTRAP;
}

int sigaction(int sig, const struct sigaction *act, struct sigaction *old) {
    if (!real_sigaction) real_sigaction = (sigaction_fn)dlsym(RTLD_NEXT, "sigaction");
    if (sig <= 0 || sig >= MAXSIG || !is_fault_signal(sig))
        return real_sigaction(sig, act, old);

    sa_fn prev = orig_handler[sig];
    struct sigaction mine;
    const struct sigaction *use = act;
    int wrapping = act && (act->sa_flags & SA_SIGINFO) && (uintptr_t)act->sa_sigaction > 1;

    if (wrapping) {
        mine = *act;
        mine.sa_sigaction = wrapper;
        use = &mine;
        orig_handler[sig] = act->sa_sigaction; /* set before install: no gap */
    }

    int r = real_sigaction(sig, use, old);

    if (r != 0) {
        orig_handler[sig] = prev;
        return r;
    }
    /* Report the caller's own handler back, not our wrapper. */
    if (old && (old->sa_flags & SA_SIGINFO) && old->sa_sigaction == wrapper)
        old->sa_sigaction = prev;
    if (act && !wrapping)
        orig_handler[sig] = NULL;
    if (wrapping) {
        say("trapfix: wrapped signal ");
        say_num(sig);
        say(" in pid ");
        say_num(getpid());
        say("\n");
    }
    return r;
}