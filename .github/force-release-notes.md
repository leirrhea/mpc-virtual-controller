**Force Virtual Controller 0.1.4**: the Akai Force version of [MPC Virtual Controller](https://github.com/leirrhea/mpc-virtual-controller) by leirrhea. It puts the Force's whole top panel on your Windows PC, with the Force's own screen live in the middle.

**Fully tested on a real Akai Force** (MPC OS 3.9.1 with MockbaMod): every button, pad, Q-Link, the data dial, the crossfader, NAVIGATE and the arrows, the lights, the pad colours, the knob displays and the screen.

### Download
- **Force-Virtual-Controller-0.1.4-windows.zip**: the program with its README, licence and credits. Unzip it and double-click `Force Virtual Controller.exe`.
- **Force-Virtual-Controller-0.1.4.exe**: the program on its own.

### What it does
- Copies the remote add-in to `/tmp` on the Force, starts it beside MPC on its own port (6721), and opens the panel. When you close the panel, it stops the add-in again. Nothing installed on the Force is changed.
- The first time it runs, it asks for the Force's address and saves it in `config.json` next to the program.
- Two layouts: the full machine, and Expander, which has a big screen and large knob displays.
- Button lights, pad and track colours, and knob displays all come from the Force.

### Needs
- An Akai Force on your network with SSH access as `root` using a key. Tested with MockbaMod.
- Windows 10/11 (with its built-in `ssh`/`scp`).

See `README-FORCE.md` for how to use it and for troubleshooting.

### Credits
- **leirrhea**: [MPC Virtual Controller](https://github.com/leirrhea/mpc-virtual-controller), the app this is built on.
- **jacob-sabella**: [mpc-addin-remote](https://github.com/jacob-sabella/mpc-addin-remote), the add-in that runs on the Force. The Force changes to it (NAVIGATE and the arrows, crossfader) are on [sunskiefer/mpc-addin-remote, branch force-panel](https://github.com/sunskiefer/mpc-addin-remote/tree/force-panel) and offered to jacob-sabella as a pull request.

Unofficial; not affiliated with or endorsed by Akai Professional / inMusic. MIT licence, the same as the original app; bundled third-party parts are listed in `THIRD_PARTY.txt`.
