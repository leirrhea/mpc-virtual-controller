#!/bin/sh
# Run on the MPC as root (install_usb_audio.ps1 uploads this next to the .new files).
# Moves libmpc_usb32.so/usbaudio.conf/launch.sh and the systemd drop-in into place,
# preferring the persistent /etc layer (or the writable upper layer under a stacked
# read-only /etc on MPC OS 3.10.1+); /run is the last resort and is not persistent.
set -e
D=/data/mpc-addins/usb32
cd "$D"
for f in libmpc_usb32.so usbaudio.conf launch.sh; do
  if [ -f "$f" ]; then cp -f "$f" "$f.prev" 2>/dev/null || true; fi
done
mv -f libmpc_usb32.so.new libmpc_usb32.so
mv -f usbaudio.conf.new usbaudio.conf
mv -f launch.sh.new launch.sh
chmod 755 launch.sh libmpc_usb32.so

UP=$(awk '$2 == "/etc" { n++; t[n] = $3; o[n] = $4 }
  END {
    if (n < 2 || t[n] != "overlay" || o[n] !~ /(^|,)ro(,|$)/ || o[n] !~ /lowerdir=([^,]*:)?\/etc(:|,|$)/) exit 1
    for (i = n - 1; i >= 1; i--)
      if (t[i] == "overlay" && o[i] ~ /(^|,)rw(,|$)/ && match(o[i], /upperdir=[^,]*/)) {
        u = substr(o[i], RSTART + 9, RLENGTH - 9)
        gsub(/\\040/, " ", u); gsub(/\\011/, "\t", u); gsub(/\\012/, "\n", u); gsub(/\\134/, "\\", u)
        print u; exit 0
      }
    exit 1
  }' /proc/mounts 2>/dev/null) || true

if ( : > /etc/systemd/system/acvs.service.d/.mpc-usb-probe ) 2>/dev/null; then
  rm -f /etc/systemd/system/acvs.service.d/.mpc-usb-probe
  DDIR=/etc/systemd/system/acvs.service.d
  INUPPER=
elif [ -n "$UP" ] && [ -d "$UP/systemd/system/acvs.service.d" ]; then
  DDIR="$UP/systemd/system/acvs.service.d"
  INUPPER=1
else
  DDIR=/run/systemd/system/acvs.service.d
  INUPPER=
fi
mkdir -p "$DDIR"
if [ -f "$DDIR/91-mpc-usb-audio.conf" ]; then
  cp -f "$DDIR/91-mpc-usb-audio.conf" "$DDIR/91-mpc-usb-audio.conf.prev" 2>/dev/null || true
fi
mv -f 91-mpc-usb-audio.conf.new "$DDIR/91-mpc-usb-audio.conf.new"
mv -f "$DDIR/91-mpc-usb-audio.conf.new" "$DDIR/91-mpc-usb-audio.conf"
if [ -n "$INUPPER" ]; then
  # systemd's read-only /etc overlay caches the old directory view; drop caches so it sees the new file
  sync
  echo 2 > /proc/sys/vm/drop_caches 2>/dev/null || true
fi
rm -f /run/systemd/system/acvs.service.d/zzz-usb32-prototype.conf
rm -f /run/systemd/system/acvs.service.d/91-mpc-usb-audio.conf
systemctl daemon-reload
echo "MPC USB audio add-in installed: drop-in $DDIR/91-mpc-usb-audio.conf"
