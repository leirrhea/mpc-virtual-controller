#!/bin/sh
# Run on the MPC as root: remove the 32-channel USB audio add-in drop-in.
set -e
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
rm -f /etc/systemd/system/acvs.service.d/91-mpc-usb-audio.conf
rm -f /run/systemd/system/acvs.service.d/zzz-usb32-prototype.conf /run/systemd/system/acvs.service.d/91-mpc-usb-audio.conf
if [ -n "$UP" ]; then
  rm -f "$UP/systemd/system/acvs.service.d/91-mpc-usb-audio.conf"
  sync
  echo 2 > /proc/sys/vm/drop_caches 2>/dev/null || true
fi
systemctl daemon-reload
echo "MPC USB audio add-in drop-in removed"
