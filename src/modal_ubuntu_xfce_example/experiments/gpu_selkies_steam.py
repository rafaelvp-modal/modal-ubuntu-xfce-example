"""
Steam + Proton desktop on an L4 GPU in a Modal Sandbox, streamed to your browser
(video + audio) with Selkies, via the linuxserver/steam image.

s6-overlay's /init can't run in a Modal Sandbox (it must be PID 1), so
mini_s6.py (keep it next to this file) starts the image's services instead.

Run:   python gpu_selkies_steam.py
Stop:  Ctrl+C (flushes the Steam volume, then terminates the sandbox)
"""
import secrets
import time
from pathlib import Path

import modal

APP_NAME = "aom-cloud-gaming"
HTTP_PORT = 3000  # linuxserver nginx (plain HTTP); Modal's tunnel adds TLS
GPU = "a10g"

app = modal.App.lookup(APP_NAME, create_if_missing=True)

# Steam library for installed games, mounted at /data. In Steam: Settings >
# Storage > Add Drive > /data. (/config stays on local disk: Steam and the
# desktop need sockets and pipes there, which Volumes don't support.)
library_vol = modal.Volume.from_name("aom-steam-library", create_if_missing=True, version=2)

image = (
    modal.Image.from_registry("lscr.io/linuxserver/steam:latest", add_python="3.12")
    .run_commands(
        "(apt-get update && apt-get install -y --no-install-recommends "
        "vulkan-tools mesa-utils pciutils && rm -rf /var/lib/apt/lists/*) "
        "|| echo 'apt not available, skipping diagnostic tools'"
    )
    # GE-Proton (latest release) and Valve's official Windows Steam installer.
    .run_commands(
        "mkdir -p /opt/proton && "
        "URL=$(curl -fsSL https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest "
        # Pick the x86_64 build (<tag>-x86_64.tar.gz); releases also ship an
        # aarch64 build, which won't run here.
        "| python3 -c \"import json,sys; r=json.load(sys.stdin); print([a['browser_download_url'] "
        "for a in r['assets'] if a['name'].endswith('-x86_64.tar.gz')][0])\") && "
        "echo \"GE-Proton: $URL\" && curl -fsSL \"$URL\" | tar -xz -C /opt/proton --strip-components=1",
        "curl -fsSL -o /opt/SteamSetup.exe "
        "https://cdn.akamai.steamstatic.com/client/installer/SteamSetup.exe",
        # Extract the installer's files (it's an NSIS archive) instead of
        # running it under Wine; steam.exe then downloads the rest of Steam.
        "apt-get update && apt-get install -y --no-install-recommends 7zip "
        "|| apt-get install -y --no-install-recommends p7zip-full",
        "mkdir -p /opt/steam-win && (7zz x -y -o/opt/steam-win /opt/SteamSetup.exe "
        "|| 7z x -y -o/opt/steam-win /opt/SteamSetup.exe) && ls -la /opt/steam-win",
    )
    .entrypoint([])
    .add_local_file(Path(__file__).parent / "mini_s6.py", "/opt/mini_s6.py", copy=True)
    .add_local_file(Path(__file__).parent / "steam_win.sh", "/opt/steam_win.sh", copy=True)
    # Desktop autostart: Windows Steam under Proton instead of Linux Steam.
    .run_commands(
        "chmod 755 /opt/steam_win.sh",
        # Proton writes a lock file and default prefix into its own folder,
        # so it must belong to the desktop user (abc, uid 1000).
        "chown -R 1000:1000 /opt/proton",
        "echo 'bash /opt/steam_win.sh &' > /defaults/autostart",
    )
)

DIAG = r"""
export XDG_RUNTIME_DIR=/tmp/xdg-diag && mkdir -p -m 700 "$XDG_RUNTIME_DIR"
export DISPLAY=${DISPLAY:-:1}

echo "===== mini_s6 summary ====="
cat /tmp/svc/mini_s6.log

for s in svc-xorg svc-pulseaudio svc-nginx svc-selkies svc-de; do
  echo
  echo "===== $s (last 15 lines) ====="
  tail -15 /tmp/svc/$s.log 2>/dev/null || echo "no log"
done

echo
echo "===== X display $DISPLAY ====="
xset q >/dev/null 2>&1 && echo "X is up" || echo "X is NOT up"

echo
echo "===== OpenGL (glxinfo -B) ====="
glxinfo -B 2>&1 | grep -E "OpenGL vendor|OpenGL renderer|direct rendering|rror" | head -8

echo
echo "===== Vulkan, NVIDIA driver only ====="
VK_ICD_FILENAMES=/etc/vulkan/icd.d/nvidia_icd.json \
  vulkaninfo --summary 2>&1 | grep -E "GPU[0-9]|deviceName|driverName|driverInfo|apiVersion|rror" | head -20

echo
echo "===== Windows Steam launcher (last 25 lines) ====="
tail -25 /tmp/steam_win.log 2>/dev/null || echo "launcher has not started yet"
"""


def main():
    password = secrets.token_urlsafe(12)

    env = modal.Secret.from_dict(
        {
            "PUID": "1000",
            "PGID": "1000",
            "TZ": "Europe/London",
            "CUSTOM_USER": "player",
            "PASSWORD": password,
            "NVIDIA_VISIBLE_DEVICES": "all",
            "NVIDIA_DRIVER_CAPABILITIES": "all",
            # X11 mode: Xvfb display that Proton games and NVIDIA Vulkan can use.
            "PIXELFLUX_WAYLAND": "false",
            # Runtime sockets must live on local disk, not a Volume.
            "XDG_RUNTIME_DIR": "/tmp/.XDG",
            # gVisor lacks futex_waitv (Proton fsync); fall back to slower sync.
            "PROTON_NO_FSYNC": "1",
            "PROTON_NO_ESYNC": "1",
        }
    )

    print(f"Starting {GPU} sandbox...")
    with modal.enable_output():
        sb = modal.Sandbox.create(
            "bash",
            "-c",
            "mkdir -p /tmp/.XDG && chown 1000:1000 /tmp/.XDG && chmod 700 /tmp/.XDG && "
            "chown 1000:1000 /data && "
            "exec python3 /opt/mini_s6.py",
            app=app,
            image=image,
            gpu=GPU,
            cpu=8,
            memory=32768,
            secrets=[env],
            volumes={"/data": library_vol},
            encrypted_ports=[HTTP_PORT],
            timeout=4 * 60 * 60,  # 4 hour hard limit
            # region="eu-west",   # pin close to London if your plan allows it
        )

    tunnel = sb.tunnels()[HTTP_PORT]

    print("Waiting for services to start...")
    time.sleep(30)

    if sb.poll() is not None:
        print(f"Sandbox exited early with code {sb.returncode}.")
        print("--- stdout ---\n" + sb.stdout.read())
        print("--- stderr ---\n" + sb.stderr.read())
        return

    diag = sb.exec("bash", "-c", DIAG)
    print(diag.stdout.read())
    diag.wait()

    print("Desktop should be up:")
    print(f"  {tunnel.url}")
    print(f"  user: player   password: {password}")
    print("\nCtrl+C to shut it down.")

    try:
        sb.wait()
    except KeyboardInterrupt:
        pass
    finally:
        print("Flushing Steam volume...")
        try:
            sb.exec("sync", "/data").wait()
        except Exception as e:  # best effort
            print(f"  volume sync skipped: {e}")
        print("Terminating sandbox...")
        sb.terminate()


if __name__ == "__main__":
    main()