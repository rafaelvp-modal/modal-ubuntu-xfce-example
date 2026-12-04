"""
Run a shell command inside the running aom-cloud-gaming sandbox.

Usage:
  python sbx_exec.py                 # run the default checks below
  python sbx_exec.py "ls /config"    # run your own command
  SBX=sb-xxxx python sbx_exec.py ... # target a specific sandbox
"""
import os
import sys

import modal

DEFAULT = r"""
export XDG_RUNTIME_DIR=/tmp/xdg-diag && mkdir -p -m 700 "$XDG_RUNTIME_DIR"
export DISPLAY=:1

echo "===== 32-bit check ====="
ls -l /lib/i386-linux-gnu/libc.so.6 2>&1
/lib/ld-linux.so.2 --version 2>&1 | head -3; echo "exit=$?"

echo
echo "===== Steam processes ====="
pgrep -a steam || echo "steam not running"

echo
echo "===== Steam bootstrap log (last 30 lines) ====="
tail -30 /config/.local/share/Steam/logs/bootstrap_log.txt 2>/dev/null \
  || ls -la /config/.local/share/Steam 2>&1 | head -20

echo
echo "===== X display ====="
xset q >/dev/null 2>&1 && echo "X is up" || echo "X is NOT up"

echo
echo "===== Vulkan, NVIDIA driver only ====="
VK_ICD_FILENAMES=/etc/vulkan/icd.d/nvidia_icd.json \
  vulkaninfo --summary 2>&1 | grep -E "GPU[0-9]|deviceName|driverName|driverInfo|apiVersion|rror" | head -20
"""


def main():
    if os.environ.get("SBX"):
        sb = modal.Sandbox.from_id(os.environ["SBX"])
    else:
        app = modal.App.lookup("aom-cloud-gaming")
        sandboxes = list(modal.Sandbox.list(app_id=app.app_id))
        if not sandboxes:
            sys.exit("No running sandbox found for aom-cloud-gaming.")
        if len(sandboxes) > 1:
            print("note: several sandboxes running: " + ", ".join(s.object_id for s in sandboxes))
            print("      set SBX=<id> to choose one\n")
        sb = sandboxes[0]
    print(f"(sandbox {sb.object_id})\n")

    cmd = " ".join(sys.argv[1:]) or DEFAULT
    p = sb.exec("bash", "-c", cmd)
    print(p.stdout.read())
    err = p.stderr.read()
    if err.strip():
        print("--- stderr ---\n" + err)
    p.wait()


if __name__ == "__main__":
    main()