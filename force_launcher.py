"""Force Virtual Controller: one program that does what START-FORCE-CONTROLLER.bat does, with no console windows.

1. Stops an add-in started earlier this way on the Force.
2. Copies the remote add-in and the Force button profile to /tmp/fvc on the Force (emptied at restart).
3. Starts that add-in beside MPC on port 6721 (hidden; it stops when the panel closes).
4. Opens the Force panel.

Nothing installed on the Force is changed. The address is read from config.json next to the program,
or asked once and saved there.
"""
import os
import subprocess
import sys
import threading
import time

os.environ["MPC_REMOTE_PORT"] = "6721"          # before the app reads it at import

import tkinter as tk
from tkinter import messagebox

import mpc_virtual_controller as m

TITLE = "Force Virtual Controller"
REMOTE_DIR = "/tmp/fvc"
STOP_OLD = ("for p in $(pidof ld-linux-armhf.so.3); do grep -aq standalone /proc/$p/cmdline && kill $p; done; "
            "sleep 1")
PREPARE = ("mkdir -p /tmp/fvc; { grep -v port /data/mpc-addins/remote/mpc_remote_addin.conf 2>/dev/null; "
           "echo port=6721; } > /tmp/fvc/mpc_remote_addin.conf")
START = ("MPC_REMOTE_ADDIN_CONF=/tmp/fvc/mpc_remote_addin.conf /lib/ld-linux-armhf.so.3 "
         "/data/mpc-addins/remote/standalone /tmp/fvc/mpc_remote_addin.so")
SSH = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=6"]


def _addin_path():
    for p in (m._res(os.path.join("addin-crossfader", "mpc_remote_addin.so")), m._res("mpc_remote_addin.so")):
        if os.path.exists(p):
            return p
    raise RuntimeError("mpc_remote_addin.so is missing next to the program (addin-crossfader folder).")


def _run(argv, timeout=30):
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, creationflags=m._no_window())
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "exit %d" % r.returncode).strip())
    return r


def start_addin(target, say):
    say("Stopping an add-in started earlier...")
    try:
        _run(["ssh", *SSH, target, STOP_OLD], 20)
    except Exception as e:
        raise RuntimeError("Could not reach the Force over SSH.\n\n%s" % e)
    say("Copying the add-in to the Force (/tmp/fvc)...")
    _run(["ssh", *SSH, target, PREPARE], 20)
    _run(["scp", *SSH, _addin_path(), "%s:%s/mpc_remote_addin.so" % (target, REMOTE_DIR)], 60)
    _run(["scp", *SSH, m.FORCE_PROFILE_PATH, "%s:%s/buttons.conf" % (target, REMOTE_DIR)], 30)
    say("Starting the add-in...")
    proc = subprocess.Popen(["ssh", *SSH, "-o", "ServerAliveInterval=5", target, START],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            creationflags=m._no_window())
    time.sleep(4)
    if proc.poll() is not None:
        err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
        raise RuntimeError("The add-in stopped right after starting.\n\n%s" % err)
    return proc


def stop_addin(target, proc):
    try:
        subprocess.run(["ssh", *SSH, target, STOP_OLD], capture_output=True, timeout=15,
                       creationflags=m._no_window())
    except Exception:
        pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass


def main():
    cfg = m.load_config()
    user = os.environ.get("MPC_SSH_USER", "root")
    root = tk.Tk()
    root.title(TITLE)
    try:
        root.iconbitmap(default=m._res("force_icon.ico"))
    except Exception:
        pass
    root.withdraw()
    host = cfg.get("host") or m.ask_host(root, "")
    if not host:
        root.destroy()
        return 1
    if host != cfg.get("host"):
        cfg["host"] = host
        m.save_config(cfg)
    target = "%s@%s" % (user, host)

    # small "starting" window while the add-in is copied and started
    root.deiconify()
    root.resizable(False, False)
    msg = tk.Label(root, text="Connecting to the Force...", font=("Segoe UI", 13), padx=40, pady=30)
    msg.pack()
    result = {}

    def work():
        try:
            result["proc"] = start_addin(target, lambda t: root.after(0, msg.config, {"text": t}))
        except Exception as e:
            result["error"] = e
        root.after(0, root.quit)

    threading.Thread(target=work, daemon=True).start()
    root.mainloop()
    root.destroy()
    if "error" in result:
        r2 = tk.Tk()
        r2.withdraw()
        messagebox.showerror(TITLE, "%s\n\nIs the Force on and on the network? Its address is in config.json "
                                    "next to this program." % result["error"])
        r2.destroy()
        return 1

    proc = result.get("proc")
    try:
        return m.main(["--model", "force", "--host", host, "--user", user]) or 0
    finally:
        stop_addin(target, proc)


if __name__ == "__main__":
    sys.exit(main())
