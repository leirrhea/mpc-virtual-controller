#!/bin/sh
# MPC USB audio add-in launcher: replace the stock libmpc_usb_audio.so with the
# 32-channel libmpc_usb32.so in LD_PRELOAD, then run the MPC app launcher.
N=""
O="$LD_PRELOAD"
OLDIFS=$IFS; IFS=:
for p in $O; do
  case "$p" in
    ""|*libmpc_usb_audio.so*) ;;
    *) N="${N:+$N:}$p" ;;
  esac
done
IFS=$OLDIFS
N="/data/mpc-addins/usb32/libmpc_usb32.so${N:+:$N}"
export LD_PRELOAD="$N"
exec /usr/bin/az01-launch-MPC
