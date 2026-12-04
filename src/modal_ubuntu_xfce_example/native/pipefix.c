/*
 * pipefix.so: LD_PRELOAD shim for gVisor, which rejects packet-mode pipes
 * (pipe2 with O_DIRECT -> EINVAL). The 64-bit Linux Steam client asserts when
 * that fails (controllerxinput_linux.cpp). On EINVAL with O_DIRECT we fall back
 * to an AF_UNIX SOCK_SEQPACKET socketpair, which keeps message boundaries like
 * a packet-mode pipe. Everything else goes straight to the real pipe2.
 *
 * Build: gcc -O2 -shared -fPIC -o pipefix.so pipefix.c -ldl
 * Debug: PIPEFIX_DEBUG=1
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

typedef int (*pipe2_fn)(int[2], int);

int pipe2(int fds[2], int flags) {
    static pipe2_fn real;
    if (!real) real = (pipe2_fn)dlsym(RTLD_NEXT, "pipe2");
    int r = real(fds, flags);
    if (r == 0 || errno != EINVAL || !(flags & O_DIRECT)) return r;

    int type = SOCK_SEQPACKET;
    if (flags & O_CLOEXEC) type |= SOCK_CLOEXEC;
    if (flags & O_NONBLOCK) type |= SOCK_NONBLOCK;
    r = socketpair(AF_UNIX, type, 0, fds);
    if (r == 0) {
        /* Make it one-way like a pipe: fds[0] reads, fds[1] writes. */
        shutdown(fds[0], SHUT_WR);
        shutdown(fds[1], SHUT_RD);
    }
    if (getenv("PIPEFIX_DEBUG"))
        fprintf(stderr, "pipefix: pipe2(O_DIRECT) -> seqpacket socketpair: %d (pid %d)\n", r, getpid());
    return r;
}
