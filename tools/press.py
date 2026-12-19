#!/usr/bin/env python3
"""Press buttons through the app's own connection code (direct HTTP), saving a screenshot after each.

Usage: press.py <host> <out-dir> NAME [NAME ...]
"""
import os
import sys
import time
import types
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import tkinter  # noqa: F401
except ImportError:          # headless Python without Tk
    tk_stub = types.ModuleType("tkinter")
    tk_stub.Frame = object
    tk_stub.__getattr__ = lambda name: object      # any Tk class the app subclasses at import time
    for sub in ("messagebox", "colorchooser", "font", "simpledialog", "ttk", "filedialog"):
        mod = types.ModuleType("tkinter." + sub)
        setattr(tk_stub, sub, mod)
        sys.modules["tkinter." + sub] = mod
    sys.modules["tkinter"] = tk_stub
import mpc_virtual_controller as m  # noqa: E402


def main():
    host, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    c = m.MPCConnection(host, direct=True)
    info = c.connect()
    print("addin", info.get("version"), info.get("width"), "x", info.get("height"))
    for name in sys.argv[3:]:
        print(name, c.button(name, hold=120))
        time.sleep(0.8)
        with urllib.request.urlopen("http://%s:6720/screen.png" % host, timeout=8) as r:
            open(os.path.join(out, "%s.png" % name), "wb").write(r.read())


if __name__ == "__main__":
    main()
