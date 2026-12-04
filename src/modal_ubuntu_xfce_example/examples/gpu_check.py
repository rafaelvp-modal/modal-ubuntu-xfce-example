"""
Go/no-go check: can the L4 render with OpenGL and Vulkan inside a Modal Sandbox?
Also dumps the linuxserver/steam service scripts so we can launch them without s6.

Run:  python gpu_check.py > gpu_check.log 2>&1   (then share gpu_check.log)
"""
import modal

app = modal.App.lookup("aom-cloud-gaming", create_if_missing=True)

image = (
    modal.Image.from_registry("lscr.io/linuxserver/steam:latest", add_python="3.12")
    .run_commands(
        "(apt-get update && apt-get install -y --no-install-recommends "
        "vulkan-tools mesa-utils pciutils xvfb xauth && rm -rf /var/lib/apt/lists/*) "
        "|| echo 'apt not available'"
    )
    .entrypoint([])
)

CHECK = r"""
export XDG_RUNTIME_DIR=/tmp/xdg && mkdir -p -m 700 $XDG_RUNTIME_DIR
export NVIDIA_DRIVER_CAPABILITIES=all

echo "===== Start Xvfb on :99 ====="
mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp > /tmp/xvfb.log 2>&1 &
sleep 3
if kill -0 $! 2>/dev/null; then echo "Xvfb running"; else echo "Xvfb died:"; cat /tmp/xvfb.log; fi
export DISPLAY=:99

echo
echo "===== OpenGL (glxinfo -B) ====="
glxinfo -B 2>&1 | grep -E "OpenGL vendor|OpenGL renderer|OpenGL version|direct rendering|Error|error" | head -10

echo
echo "===== Vulkan, NVIDIA driver only ====="
VK_ICD_FILENAMES=/etc/vulkan/icd.d/nvidia_icd.json \
  vulkaninfo --summary 2>&1 | grep -E "GPU[0-9]|deviceName|driverName|driverInfo|apiVersion|ERROR|error" | head -20

echo
echo "===== Vulkan, all drivers ====="
vulkaninfo --summary 2>&1 | grep -E "GPU[0-9]|deviceName|driverName|ERROR" | head -20

echo
echo "===== NVIDIA ICD file ====="
cat /etc/vulkan/icd.d/nvidia_icd.json

echo
echo "===== Image: OS, Selkies, services ====="
head -2 /etc/os-release
command -v selkies nginx pulseaudio pipewire Xvfb Xvnc openbox steam 2>/dev/null
ls /etc/s6-overlay/s6-rc.d/ 2>/dev/null

for d in /etc/s6-overlay/s6-rc.d/svc-*; do
  [ -f "$d/run" ] || continue
  echo
  echo "----- $d/run -----"
  cat "$d/run"
done
"""


def main():
    with modal.enable_output():
        sb = modal.Sandbox.create(
            "sleep", "infinity",
            app=app, image=image, gpu="L4", cpu=4, memory=16384, timeout=15 * 60,
        )
    try:
        p = sb.exec("bash", "-c", CHECK)
        print(p.stdout.read())
        err = p.stderr.read()
        if err.strip():
            print("--- stderr ---\n" + err)
        p.wait()
    finally:
        sb.terminate()


if __name__ == "__main__":
    main()