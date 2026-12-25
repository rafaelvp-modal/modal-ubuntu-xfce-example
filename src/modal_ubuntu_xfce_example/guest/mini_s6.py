#!/usr/bin/env python3
"""
Minimal stand-in for s6-overlay's /init, for sandboxes where /init can't be PID 1.

Reads the image's s6-rc service definitions (/etc/s6-overlay/s6-rc.d), works out
the start order from their dependencies, runs the one-shot setup scripts in
order, then starts each long-running service with a restart loop.

Logs: /tmp/svc/<name>.log   Summary: /tmp/svc/mini_s6.log
"""
import contextlib
import os
import subprocess
import threading
import time
from pathlib import Path

RC_DIR = Path("/etc/s6-overlay/s6-rc.d")
LOG_DIR = Path("/tmp/svc")
ENV_DIR = Path("/run/s6/container_environment")

# s6 internals we can't (and don't need to) run, plus services we don't want.
SKIP_PREFIXES = ("s6rc-",)
SKIP = {"svc-docker", "svc-cron", "user", "user2"}


def log(msg):
    line = f"[mini_s6 {time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_DIR / "mini_s6.log", "a") as f:
        f.write(line + "\n")


def read_type(svc):
    t = svc / "type"
    return t.read_text().strip() if t.exists() else None


def names_in(d):
    return [p.name for p in d.iterdir()] if d.is_dir() else []


def load_services():
    services = {}
    for svc in sorted(RC_DIR.iterdir()):
        if not svc.is_dir():
            continue
        services[svc.name] = {
            "path": svc,
            "type": read_type(svc),
            "deps": names_in(svc / "dependencies.d"),
            "contents": names_in(svc / "contents.d"),
        }
    return services


def topo_order(services):
    order, state = [], {}

    def visit(name, stack=()):
        if name not in services or state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            log(f"dependency cycle at {name} via {' -> '.join(stack)}; continuing")
            return
        state[name] = "visiting"
        svc = services[name]
        for dep in svc["deps"] + svc["contents"]:
            visit(dep, (*stack, name))
        state[name] = "done"
        order.append(name)

    for name in services:
        visit(name)
    return order


def write_container_env():
    """s6-overlay's with-contenv reads the environment from this directory."""
    ENV_DIR.mkdir(parents=True, exist_ok=True)
    for k, v in os.environ.items():
        if "/" in k or not k:
            continue
        with contextlib.suppress(OSError):
            (ENV_DIR / k).write_text(v)


def run_oneshot(name, svc):
    up = svc["path"] / "up"
    if not up.exists():
        return
    cmd = ["execlineb", "-P", str(up)]
    with open(LOG_DIR / f"{name}.log", "a") as logf:
        try:
            rc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT, timeout=300, check=False).returncode
        except (OSError, subprocess.SubprocessError) as e:
            rc = f"error: {e}"
    log(f"oneshot {name}: exit {rc}")


def supervise(name, run_path):
    """Run a long-running service forever, restarting it if it exits."""
    restarts = 0
    while True:
        with open(LOG_DIR / f"{name}.log", "a") as logf:
            logf.write(f"\n=== start {name} (restart #{restarts}) ===\n")
            logf.flush()
            try:
                rc = subprocess.run([str(run_path)], cwd=run_path.parent, stdout=logf,
                                    stderr=subprocess.STDOUT, check=False).returncode
            except OSError as e:  # keep trying: this thread is all that restarts the service
                rc = f"error: {e}"
        restarts += 1
        log(f"longrun {name} exited with {rc}; restart #{restarts} in 2s")
        time.sleep(2)


def main():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["PATH"] = "/command:" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    write_container_env()

    services = load_services()
    order = [
        n for n in topo_order(services)
        if n not in SKIP and not n.startswith(SKIP_PREFIXES)
    ]
    log("start order: " + " ".join(order))

    for name in order:
        svc = services[name]
        if svc["type"] == "oneshot":
            run_oneshot(name, svc)
        elif svc["type"] == "longrun":
            run_path = svc["path"] / "run"
            if run_path.exists():
                threading.Thread(target=supervise, args=(name, run_path), daemon=True).start()
                log(f"longrun {name}: started")
                time.sleep(0.5)

    log("all services launched")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
