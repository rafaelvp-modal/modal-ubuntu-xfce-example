"""
Boot an Ubuntu XFCE desktop in a Modal Sandbox and view it in your browser via noVNC.

Run:   pip install modal && modal setup   (once)
       python ubuntu_desktop.py
Stop:  Ctrl+C (terminates the sandbox)
"""
import secrets

import modal

APP_NAME = "ubuntu-desktop-mvp"
NOVNC_PORT = 6080

app = modal.App.lookup(APP_NAME, create_if_missing=True)

image = (
    modal.Image.from_registry("ubuntu:24.04", add_python="3.12")
    .env({"DEBIAN_FRONTEND": "noninteractive"})
    .apt_install(
        "xfce4",
        "xfce4-terminal",
        "xvfb",
        "x11vnc",
        "novnc",
        "websockify",
        "dbus-x11",
        "xdg-utils",
        "fonts-dejavu",
    )
)

# Xvfb = virtual screen, XFCE = desktop, x11vnc = VNC server,
# websockify serves the noVNC web client and bridges it to VNC.
STARTUP = f"""
set -e
export DISPLAY=:1
Xvfb :1 -screen 0 1920x1080x24 &
sleep 2
dbus-launch --exit-with-session startxfce4 &
x11vnc -display :1 -forever -shared -rfbport 5900 -passwd "$VNC_PASSWORD" -quiet &
exec websockify --web /usr/share/novnc {NOVNC_PORT} localhost:5900
"""


def main():
    # x11vnc only uses the first 8 characters of a password.
    password = secrets.token_urlsafe(6)[:8]

    print("Starting sandbox (first run builds the image, takes a few minutes)...")
    sb = modal.Sandbox.create(
        "bash",
        "-c",
        STARTUP,
        app=app,
        image=image,
        secrets=[modal.Secret.from_dict({"VNC_PASSWORD": password})],
        encrypted_ports=[NOVNC_PORT],
        cpu=4,
        memory=8192,
        timeout=60 * 60,  # 1 hour hard limit
        # gpu="L4",       # leave off for now; we'll add it in the next step
    )

    tunnel = sb.tunnels()[NOVNC_PORT]
    print("\nDesktop is up:")
    print(f"  {tunnel.url}/vnc.html?autoconnect=1&resize=remote")
    print(f"  VNC password: {password}")
    print("\nCtrl+C to shut it down.")

    try:
        sb.wait()
    except KeyboardInterrupt:
        pass
    finally:
        print("Terminating sandbox...")
        sb.terminate()


if __name__ == "__main__":
    main()