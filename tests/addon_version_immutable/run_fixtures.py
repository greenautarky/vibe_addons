#!/usr/bin/env python3
"""Fixtures for scripts/check_version_unpublished.py -- both directions.

Runs the LIVE script (subprocess) against a local fake registry; nothing is
stubbed inside the script. Each case is a directory with case.json:
  args      script arguments
  env       extra environment (GHCR_USER/GHCR_TOKEN unless omitted on purpose)
  registry  {"manifests": {"repo:tag": status}, "default": 404, "token_status": 200,
             "no_token_field": false, "down": false}
  exit      exact expected exit code
  out       substring that must appear in the output
must_fail/  -> exit 1 (tag exists) or 2 (cannot decide: fail closed). Never 0.
must_pass/  -> exit 0.
Coverage is asserted: an empty directory is a failure, not a pass.
"""
import json, os, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "..", "scripts", "check_version_unpublished.py")


def serve(cfg):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body=b""):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if cfg.get("down"):
                return self.reply(503)
            if self.path.startswith("/token"):
                if cfg.get("token_status", 200) != 200:
                    return self.reply(cfg["token_status"])
                return self.reply(200, b"{}" if cfg.get("no_token_field") else b'{"token":"t"}')
            if self.path.startswith("/v2/"):
                if self.headers.get("Authorization") != "Bearer t":
                    return self.reply(401)
                key = self.path[len("/v2/"):].replace("/manifests/", ":")
                return self.reply(cfg.get("manifests", {}).get(key, cfg.get("default", 404)))
            self.reply(404)
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def run_case(path):
    case = json.load(open(os.path.join(path, "case.json")))
    srv = serve(case.get("registry", {}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GHCR_", "GA_REGISTRY"))}
    env.update(case.get("env", {}))
    env["GA_REGISTRY"] = f"http://127.0.0.1:{srv.server_port}"
    if case.get("unreachable"):
        env["GA_REGISTRY"] = "http://127.0.0.1:1"
    p = subprocess.run([sys.executable, SCRIPT] + case["args"], env=env, capture_output=True, text=True, timeout=60)
    srv.shutdown()
    out = p.stdout + p.stderr
    ok = p.returncode == case["exit"] and case.get("out", "") in out
    return ok, p.returncode, out


def main():
    bad = total = 0
    for kind in ("must_fail", "must_pass"):
        d = os.path.join(HERE, kind)
        cases = sorted(c for c in os.listdir(d) if os.path.isfile(os.path.join(d, c, "case.json"))) if os.path.isdir(d) else []
        if not cases:
            print(f"FAIL: no {kind} cases found -- a gate with zero fixtures proves nothing")
            return 1
        for c in cases:
            total += 1
            ok, rc, out = run_case(os.path.join(d, c))
            if kind == "must_pass" and rc != 0:
                ok = False
            if kind == "must_fail" and rc == 0:
                ok = False
            print(f"{'ok  ' if ok else 'FAIL'} {kind}/{c} (exit {rc})")
            if not ok:
                bad += 1
                print("     " + out.strip().replace("\n", "\n     "))
    print(f"{total - bad}/{total} fixtures behave as required")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
