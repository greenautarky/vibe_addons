#!/usr/bin/env python3
"""Hold verdicts for tools/check_pin_drift.sh (same shape as the OS repo's pin hold).

A hold is declared in tools/pin-drift-holds.json:

    {"holds": {"<add-on directory>": {"reason": "<why, who decided>",
                                       "until":  "YYYY-MM-DD",
                                       "pinned": "<the version the store pins and holds>",
                                       "up_to":  "<newest published version excused>"}}}

All four are mandatory. until must be a real date, not in the past and at most 30 days
ahead: a hold must end, or it becomes a permanent blind spot. pinned must equal the version
read from the add-on config (a pin that moves, or cannot be read, is not what was held).
up_to: the hold excuses only published versions <= up_to, so a version published AFTER the
hold was granted turns the check red again. pinned and up_to are plain versions
(1.2.3 or 1.2.3-4).

  validate <holds.json> <addon,addon,...>   print one line per invalid hold; rc 1 if any
  check    <holds.json> <addon> <pinned> <published>
           rc 0 excused (prints the hold), 1 no hold, 3 hold present but does not excuse
           (prints why), 4 hold present but invalid (prints why)
GA_TODAY (YYYY-MM-DD) overrides today, for the fixtures.
"""
import datetime
import json
import os
import re
import sys

MAX_DAYS = 30


def today():
    t = os.environ.get("GA_TODAY")
    return datetime.date.fromisoformat(t) if t else datetime.date.today()


VERSION_RE = re.compile(r"\d+(\.\d+)*(-\d+)?")


def plain(v):
    return isinstance(v, str) and VERSION_RE.fullmatch(v) is not None


def vkey(v):
    """Numeric ordering of a plain version: 0.9.0 < 0.10.0, 2.12.1 < 2.12.1-1 < 2.14.4-1."""
    base, _, rev = v.partition("-")
    return ([int(x) for x in base.split(".")], int(rev) if rev else 0)


def load(path):
    if not os.path.exists(path):
        return {}, None
    try:
        with open(path) as f:
            data = json.load(f)
        holds = data["holds"]
        if not isinstance(holds, dict):
            raise ValueError("holds is not an object")
        return holds, None
    except (ValueError, KeyError, TypeError) as e:
        return {}, "%s is not valid JSON in the expected shape (%s)" % (path, e)


def problems(name, h):
    """Why this hold is invalid, or []"""
    out = []
    if not isinstance(h, dict):
        return ["hold is not an object"]
    if not str(h.get("reason", "")).strip():
        out.append("no reason")
    until = h.get("until")
    if not until:
        out.append("no until date")
    else:
        try:
            d = datetime.date.fromisoformat(str(until))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(until)):
                raise ValueError
        except ValueError:
            out.append("until %r is not YYYY-MM-DD" % (until,))
        else:
            if d < today():
                out.append("expired on %s" % until)
            elif (d - today()).days > MAX_DAYS:
                out.append("until %s is more than %d days ahead (a hold must end)" % (until, MAX_DAYS))
    for f in ("pinned", "up_to"):
        v = h.get(f)
        if v is None or v == "":
            out.append("no %s" % f)
        elif not plain(v):
            out.append("%s %r is not a plain version (1.2.3 or 1.2.3-4)" % (f, v))
    return out


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    cmd, path = argv[1], argv[2]
    holds, err = load(path)
    if cmd == "validate":
        bad = 0
        if err:
            print(err)
            return 1
        known = set(filter(None, argv[3].split(","))) if len(argv) > 3 else set()
        for name, h in sorted(holds.items()):
            why = problems(name, h)
            if name not in known:
                why.append("no such add-on in the store")
            for w in why:
                print("%s - %s" % (name, w))
                bad += 1
        return 1 if bad else 0
    if cmd == "check":
        name, pinned, published = argv[3], argv[4], argv[5]
        h = holds.get(name)
        if h is None:
            return 1
        bad = problems(name, h)
        if bad:
            print("hold is invalid: %s" % "; ".join(bad))
            return 4
        if h["pinned"] != pinned:
            print("hold is for pin %s but the store pins %r" % (h["pinned"], pinned))
            return 3
        if not plain(published):
            print("published version %r is not a plain version, cannot compare it with up_to %s" % (published, h["up_to"]))
            return 3
        print("until %s: %s" % (h.get("until"), h.get("reason")))
        if vkey(published) > vkey(h["up_to"]):
            print("hold covers up to %s only, but %s is published" % (h["up_to"], published))
            return 3
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
