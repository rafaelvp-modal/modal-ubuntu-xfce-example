/*
 * reaper64: 64-bit stand-in for Steam's 32-bit `reaper`, which gVisor cannot
 * execute (no 32-bit ELF support; execve fails and the launch falls back to /bin/sh).
 *
 * Steam runs:  reaper SteamLaunch AppId=N [other args] -- <command...>
 * Like the original, we become a child subreaper, run <command> in its own
 * process group, forward termination signals to that group, wait until every
 * descendant has exited, and exit with the command's status.
 *
 * Build: gcc -O2 -o reaper reaper64.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile pid_t child_pgid;

static void forward(int sig) {
    if (child_pgid > 0) kill(-child_pgid, sig);
}

int main(int argc, char **argv) {
    int i = 1;
    while (i < argc && strcmp(argv[i], "--") != 0) i++;
    if (i + 1 >= argc) {
        fprintf(stderr, "reaper64: usage: reaper [args] -- command...\n");
        return 127;
    }
    char **cmd = &argv[i + 1];

    prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0);

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = forward;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;
    int sigs[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2};
    for (unsigned k = 0; k < sizeof sigs / sizeof sigs[0]; k++) sigaction(sigs[k], &sa, NULL);

    pid_t pid = fork();
    if (pid < 0) { perror("reaper64: fork"); return 127; }
    if (pid == 0) {
        setpgid(0, 0);
        for (unsigned k = 0; k < sizeof sigs / sizeof sigs[0]; k++) signal(sigs[k], SIG_DFL);
        execvp(cmd[0], cmd);
        fprintf(stderr, "reaper64: exec %s: %s\n", cmd[0], strerror(errno));
        _exit(127);
    }
    setpgid(pid, pid);
    child_pgid = pid;

    int status = 0, main_status = 0;
    for (;;) {
        pid_t w = waitpid(-1, &status, 0);
        if (w < 0) {
            if (errno == EINTR) continue;
            break; /* ECHILD: every descendant is gone */
        }
        if (w == pid) main_status = status;
    }
    if (WIFEXITED(main_status)) return WEXITSTATUS(main_status);
    if (WIFSIGNALED(main_status)) return 128 + WTERMSIG(main_status);
    return 0;
}
