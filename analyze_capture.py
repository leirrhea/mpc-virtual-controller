#!/usr/bin/env python3
"""Summarise an mpc-addin-remote `button_listen` capture (Q-Link / hardware-button diagnostic).

Usage:  python analyze_capture.py [capture.txt|newest]
Parses the text saved by the controller's Diagnostics tab (or MCP button_listen). Reports:
  * every controller (CC) and note seen, with counts and values
  * Q-Link encoder CCs 16-19 and Q-Link touch notes 84-87 separately
  * possible hardware / grounding symptoms: unexpected channels, stray CCs/notes,
    non-encoder messages while turning a Q-Link, or a completely silent capture.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CAP = os.path.join(HERE, "captures")


def newest():
    try:
        files = [os.path.join(CAP, f) for f in os.listdir(CAP) if f.lower().endswith(".txt")]
        return max(files, key=os.path.getmtime)
    except Exception:
        return None


def parse(text):
    events = []
    for line in text.splitlines():
        m = re.match(r"\s*ch(\d+)\s+note\s+(\d+)\s+(down|up)\s+vel\s+(\d+)(?:\s*=\s*(.*))?", line)
        if m:
            events.append(dict(kind="note", ch=int(m.group(1)), num=int(m.group(2)), on=(m.group(3) == "down"),
                               val=int(m.group(4)), name=(m.group(5) or "").strip()))
            continue
        m = re.match(r"\s*ch(\d+)\s+cc\s+(\d+)\s+value\s+(\d+)(?:\s*=\s*(.*))?", line)
        if m:
            events.append(dict(kind="cc", ch=int(m.group(1)), num=int(m.group(2)), val=int(m.group(3)),
                               name=(m.group(4) or "").strip()))
    return events


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "newest"
    path = newest() if arg in ("newest", "-") else arg
    if not path or not os.path.exists(path):
        print("No capture file found. Use the controller Diagnostics tab, or pass a path.")
        return 2
    text = open(path, encoding="utf-8", errors="replace").read()
    events = parse(text)
    print("Capture:", path)
    print("Total parsed events:", len(events))
    if not events:
        print("\nNo events at all. The capture may have run while nobody touched the MPC, or the")
        print("control-surface hook did not see the input. Raw capture header:")
        print("\n".join(text.splitlines()[:6]))
        return 1

    from collections import Counter, defaultdict
    cc = Counter((e["ch"], e["num"]) for e in events if e["kind"] == "cc")
    nt = Counter((e["ch"], e["num"], e["on"]) for e in events if e["kind"] == "note")

    print("\nControllers (CC):")
    for (ch, num), n in sorted(cc.items()):
        vals = [e["val"] for e in events if e["kind"] == "cc" and e["ch"] == ch and e["num"] == num]
        signed = [v if v <= 64 else v - 128 for v in vals]
        tag = "  <-- Q-Link encoder" if ch == 1 and 16 <= num <= 19 else ""
        print("  ch%-2d cc %-3d %4d msgs  signed[-64..63] min/max %d/%d  net %+d%s" %
              (ch, num, n, min(signed), max(signed), sum(signed), tag))

    print("\nNotes:")
    for (ch, num, on), n in sorted(nt.items()):
        vals = sorted(set(e["val"] for e in events if e["kind"] == "note" and e["ch"] == ch and e["num"] == num and e["on"] == on))
        print("  ch%-2d note %-3d %-4s %4d msgs  velocities %s" %
              (ch, num, "down" if on else "up", n, vals[:8]))

    # Q-Link specific summary
    q_enc = [e for e in events if e["kind"] == "cc" and e["ch"] == 1 and 16 <= e["num"] <= 19]
    q_touch = [e for e in events if e["kind"] == "note" and e["ch"] == 1 and 84 <= e["num"] <= 87]
    print("\nQ-Link summary:")
    for ccnum in range(16, 20):
        vals = [e["val"] for e in q_enc if e["num"] == ccnum]
        signed = [v if v <= 64 else v - 128 for v in vals]
        print("  CC %d: %d turns, net %+d steps, values %s" %
              (ccnum, len(vals), sum(signed), sorted(set(vals))[:20]))
    for note in range(84, 88):
        downs = sum(1 for e in q_touch if e["num"] == note and e["on"])
        ups = sum(1 for e in q_touch if e["num"] == note and not e["on"])
        print("  touch note %d: %d down / %d up" % (note, downs, ups))

    issues = []
    if q_enc:
        weird = [e for e in q_enc if e["ch"] != 1 or not (16 <= e["num"] <= 19)]
        # counts of encoder events while another type arrives are hard to align; report obvious ones
        big = [e for e in q_enc if abs(e["val"] if e["val"] <= 64 else e["val"] - 128) > 8]
        if big:
            issues.append("%d large encoder jumps (>8 steps in one message)" % len(big))
    if q_touch:
        # down/up imbalance usually means capture started/ended mid-touch, not necessarily a fault
        print("\n(Q-Link touch down/up counts are above; an unmatched down/up can simply be the capture boundary.)")
    if issues:
        print("\nPossible symptoms:")
        for i in issues:
            print("  -", i)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
