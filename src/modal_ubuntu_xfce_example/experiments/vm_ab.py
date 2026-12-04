"""
A/B test: run the exact same Wine + Steam + AoM: Retold setup in a Modal VM
sandbox (real Linux kernel, CPU only) instead of gVisor.

Before running this, snapshot the gVisor sandbox's setup into the Volume
(/data/aom_ab.tar). See the instructions that came with this file.

Run:   python vm_ab.py        (keep next to gpu_selkies_steam.py and mini_s6.py)
Stop:  Ctrl+C
"""
import secrets
import sys
import time
from pathlib import Path

import modal

sys.path.insert(0, str(Path(__file__).parent))
import gpu_selkies_steam as g  # reuse the same app, image and Volume

HTTP_PORT = 3000

# Unpack the snapshot onto the VM's local disk in the background, then start the
# desktop services exactly as in the gVisor sandbox.
STARTUP = (
    "mkdir -p /tmp/.XDG && chown 1000:1000 /tmp/.XDG && chmod 700 /tmp/.XDG && "
    "(echo \"extract start $(date +%T)\" > /tmp/ab.log; "
    " tar -xf /data/aom_ab.tar -C / >> /tmp/ab.log 2>&1 && "
    " chown -R 1000:1000 /config/wine-steam /config/steam-win64 >> /tmp/ab.log 2>&1 && "
    " echo \"extract done $(date +%T)\" >> /tmp/ab.log && touch /tmp/ab-ready) & "
    "exec python3 /opt/mini_s6.py"
)


def main():
    password = secrets.token_urlsafe(12)
    env = modal.Secret.from_dict(
        {
            "PUID": "1000",
            "PGID": "1000",
            "TZ": "Europe/London",
            "CUSTOM_USER": "player",
            "PASSWORD": password,
            "PIXELFLUX_WAYLAND": "false",
            "XDG_RUNTIME_DIR": "/tmp/.XDG",
        }
    )

    print("Starting VM sandbox (CPU only)...")
    with modal.enable_output():
        sb = modal.Sandbox.create(
            "bash", "-c", STARTUP,
            app=g.app,
            image=g.image,
            runtime="vm",
            cpu=8,
            memory=32768,
            secrets=[env],
            volumes={"/data": g.library_vol},
            encrypted_ports=[HTTP_PORT],
            timeout=3 * 60 * 60,
        )

    tunnel = sb.tunnels()[HTTP_PORT]
    print(f"\nVM sandbox: {sb.object_id}")
    print(f"Desktop:    {tunnel.url}")
    print(f"Login:      player / {password}")
    print("\nUnpacking the snapshot takes several minutes. Check progress with:")
    print(f"  SBX={sb.object_id} python sbx_exec.py 'cat /tmp/ab.log; df -h /config | tail -1'")
    print("\nCtrl+C to shut it down.")

    try:
        while sb.poll() is None:
            time.sleep(5)
        print(f"VM sandbox exited with code {sb.returncode}")
        print(sb.stderr.read()[-3000:])
    except KeyboardInterrupt:
        pass
    finally:
        sb.terminate()


if __name__ == "__main__":
    main()