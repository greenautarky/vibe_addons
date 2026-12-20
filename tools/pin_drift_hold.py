#!/usr/bin/env python3
"""Hold verdicts for tools/check_pin_drift.sh (same shape as the OS repo's pin hold).

A hold is declared in tools/pin-drift-holds.json:

    {"holds": {"<add-on directory>": {"reason": "<why, who decided>",
                                       "until":  "YYYY-MM-DD",
                                       "up_to":  "<newest published version excused>"}}}

reason and until are mandatory. until must be a real date, not in the past and at most
30 days ahead: a hold must end, or it becomes a permanent blind spot. up_to is optional and
recommended: when present the hold excuses only published versions <= up_to, so a version
published AFTER the hold was granted turns the check red again.

  validate <holds.json> <addon,addon,...>   print one line per invalid hold; rc 1 if any
  check    <holds.json> <addon> <published> print the hold; rc 0 excused, 1 no hold,
                                            3 hold present but does not cover <published>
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


def vkey(v):
    return [int(x) if x.isdigit() else x for x in re.split(r"[.\-]", v)]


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
            out.append("until %r is not YYYY-MM-DD" % until)
        else:
            if d < today():
                out.append("expired on %s" % until)
            elif (d - today()).days > MAX_DAYS:
                out.append("until %s is more than %d days ahead (a hold must end)" % (until, MAX_DAYS))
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
        name, published = argv[3], argv[4]
        h = holds.get(name)
        if h is None:
            return 1
        up_to = h.get("up_to")
        print("until %s: %s" % (h.get("until"), h.get("reason")))
        if up_to and vkey(published) > vkey(up_to):
            print("hold covers up to %s only, but %s is published" % (up_to, published))
            return 3
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
