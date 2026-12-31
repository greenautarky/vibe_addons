#!/usr/bin/env python3
"""store-pull-sync never downgrades and never opens a second PR for one change.

Runs the LIVE workflow's render, PR and guard steps (extracted from the YAML,
never a copy) in a clone of a local bare repo, with a stub `gh`. Exit 2 when a
step cannot be found or fewer checks ran than declared.
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "store-pull-sync.yml"
EXPECTED_CHECKS = 24

steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["pull-sync"]["steps"]


def step(name_part):
    hits = [s for s in steps if name_part in s.get("name", "")]
    if len(hits) != 1:
        print(f"FAIL: step '{name_part}' not found exactly once")
        sys.exit(2)
    return hits[0]["run"]


RENDER, OPEN, GUARD = step("Render each add-on"), step("Open a PR"), step("Fail if any add-on")

STUB = r"""#!/usr/bin/env python3
import base64, json, os, sys
a = sys.argv[1:]
d = os.environ["STUB_DIR"]
if a[0] == "api":
    repo = a[1].split("/")[2]
    path = f"{d}/src-{repo}.yaml"
    if not os.path.exists(path):
        sys.exit(1)
    print(base64.b64encode(open(path, "rb").read()).decode())
    sys.exit(0)
prs = json.load(open(f"{d}/prs.json"))
opt = lambda n: a[a.index(n) + 1]
if a[:2] == ["pr", "list"]:
    print(json.dumps([{"isCrossRepository": p["fork"]} for p in prs if p["head"] == opt("--head")]))
elif a[:2] == ["pr", "create"]:
    prs.append({"head": opt("--head"), "title": opt("--title"), "fork": False})
    json.dump(prs, open(f"{d}/prs.json", "w"))
else:
    sys.exit(f"stub gh: unexpected {a}")
"""


def cfg(version, extra=""):
    return f"---\nname: x\nversion: {version}\nslug: x\nimage: i\n{extra}"


class Store:
    """A bare repo standing in for this store, plus the stub's state."""

    def __init__(self, td, version):
        self.td = pathlib.Path(td)
        self.stub = self.td / "stub"
        (self.stub / "bin").mkdir(parents=True)
        (self.stub / "bin" / "gh").write_text(STUB)
        (self.stub / "bin" / "gh").chmod(0o755)
        (self.stub / "prs.json").write_text("[]")
        self.env = dict(os.environ, PATH=f"{self.stub}/bin:{os.environ['PATH']}",
                        STUB_DIR=str(self.stub), HOME=str(self.td), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@invalid")
        self.bare = self.td / "bare.git"
        self.git(self.td, "init", "-q", "--bare", "-b", "main", str(self.bare))
        seed = self.td / "seed"
        self.git(self.td, "clone", "-q", str(self.bare), str(seed))
        (seed / "scripts").mkdir()
        for f in ("render_store_config.py", "store_version_guard.py"):
            src = ROOT / "scripts" / f
            if src.exists():
                (seed / "scripts" / f).write_bytes(src.read_bytes())
        for d, repo, slug in (("influxdb", "influxDBv1", "ga_influxdbv1"),
                              ("tailscale", "ga_tailscale", "ga_tailscale")):
            (seed / d).mkdir()
            (seed / d / "config.yaml").write_text(self.rendered(cfg(version), slug, repo))
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-qm", "seed")
        self.git(seed, "push", "-q", "origin", "HEAD:main")
        self.source("influxDBv1", cfg(version))
        self.source("ga_tailscale", cfg(version))
        self.runs = 0

    def rendered(self, text, slug, repo):
        src = self.td / "render-in.yaml"
        src.write_text(text)
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "render_store_config.py"), str(src),
             "--image", f"ghcr.io/o/{slug}-{{arch}}", "--name", slug, "--source-repo", repo],
            check=True, capture_output=True, text=True).stdout

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                              capture_output=True, text=True,
                              env=getattr(self, "env", None)).stdout

    def source(self, repo, text):
        path = self.stub / f"src-{repo}.yaml"
        if text is None:
            path.unlink()
        else:
            path.write_text(text)

    def prs(self):
        return json.loads((self.stub / "prs.json").read_text())

    def branches(self):
        out = self.git(self.bare, "for-each-ref", "--format=%(refname:short) %(objectname)",
                       "refs/heads")
        return {n: h for n, h in (l.split() for l in out.splitlines()) if n != "main"}

    def sweep(self):
        """One workflow run: fresh checkout, render, PR step, guard step."""
        self.runs += 1
        work = self.td / f"work{self.runs}"
        self.git(self.td, "clone", "-q", str(self.bare), str(work))
        tmp = self.td / f"tmp{self.runs}"
        tmp.mkdir()
        out = tmp / "out"
        out.touch()
        env = dict(self.env, GITHUB_OUTPUT=str(out), ONLY="", OWNER="o", GH_TOKEN="x")

        def run(script, **extra):
            p = subprocess.run(["bash", "-c", script.replace("/tmp/", f"{tmp}/")], cwd=work,
                               env=dict(env, **extra), capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr

        rc, log = run(RENDER)
        o = dict(l.split("=", 1) for l in out.read_text().splitlines() if "=" in l)
        res = {"render_rc": rc, "log": log, "open_rc": 0, "guard_rc": 0}
        if rc == 0 and o.get("changed"):
            res["open_rc"], olog = run(OPEN, CHANGED=o["changed"])
            res["log"] += olog
        if rc == 0:
            res["guard_rc"], glog = run(GUARD, UNREADABLE=o.get("unreadable", ""),
                                        BADVERSION=o.get("badversion", ""))
            res["log"] += glog
        res["rc"] = res["render_rc"] or res["open_rc"] or res["guard_rc"]
        return res


ran, failed = 0, []


def check(label, ok, detail=""):
    global ran
    ran += 1
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        failed.append(label)
        print("       " + detail.strip().replace("\n", "\n       ")[-1200:])


def case(store_version, source_version, extra=""):
    with tempfile.TemporaryDirectory() as td:
        s = Store(td, store_version)
        s.source("influxDBv1", cfg(source_version, extra))
        r = s.sweep()
        return r, s.prs(), s.branches()


print("MUST act on:")
for store, source, extra in [
    ("0.0.25", "0.0.26", ""),
    ("2.12.1-13", "2.14.4-1", ""),
    ("2.12.1-2", "2.12.1-13", ""),
    ("2.14.4", "2.14.4-1", ""),
    ("1.3.0-rc.2", "1.3.0-rc.10", ""),
    ("1.3.0-rc.1", "1.3.0", ""),
    ("0.0.26", "0.0.26", "options: {a: 1}\n"),
]:
    r, prs, br = case(store, source, extra)
    want = f"ci/store-pull-influxdb-{source}"
    check(f"store {store} <- source {source}{' (config change)' if extra else ''}: one PR",
          r["rc"] == 0 and [p["head"] for p in prs] == [want] and list(br) == [want], r["log"])

print("MUST NOT act on:")
for store, source in [
    ("0.0.26", "0.0.25"),        # the real case: 87+ PRs
    ("2.12.1-13", "2.12.1-2"),
    ("2.14.4-1", "2.14.4"),
    ("2.14.4-1", "2.12.1-13"),
    ("1.3.0", "1.3.0-rc.1"),
]:
    r, prs, br = case(store, source)
    check(f"store {store} <- source {source}: no PR, no branch, a warning, run green",
          r["rc"] == 0 and not prs and not br and "::warning::influxdb" in r["log"], r["log"])

print("MUST stop loudly on an unreadable version:")
for label, store, source in [("source 'latest'", "0.0.26", "latest"),
                             ("source is a YAML number", "0.0.26", "1.10"),
                             ("source has none", "0.0.26", '""'),
                             ("store is unreadable", "latest", "0.0.26")]:
    r, prs, br = case(store, source)
    check(f"{label}: run RED, no PR",
          r["rc"] != 0 and not prs and not br and "::error::" in r["log"], r["log"])

with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.25")
    s.source("influxDBv1", cfg("latest"))
    s.source("ga_tailscale", cfg("0.0.26"))
    r = s.sweep()
    check("one unreadable add-on does not block the other, run still RED",
          r["rc"] != 0 and [p["head"] for p in s.prs()] == ["ci/store-pull-tailscale-0.0.26"], r["log"])

print("ONE PR per add-on and version:")
with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.25")
    s.source("influxDBv1", cfg("0.0.26"))
    first = s.sweep()
    head = s.branches()
    second = s.sweep()
    check("same change swept twice: one PR",
          first["rc"] == 0 and second["rc"] == 0 and len(s.prs()) == 1, second["log"])
    check("same change swept twice: nothing new pushed", s.branches() == head, second["log"])
    s.source("influxDBv1", cfg("0.0.26", "options: {a: 1}\n"))
    third = s.sweep()
    br = "ci/store-pull-influxdb-0.0.26"
    check("source changes at the same version: same PR, branch fast-forwarded",
          third["rc"] == 0 and len(s.prs()) == 1 and list(s.branches()) == [br]
          and s.branches()[br] != head[br]
          and "options" in s.git(s.bare, "show", f"{br}:influxdb/config.yaml")
          and s.git(s.bare, "merge-base", head[br], br).strip() == head[br], third["log"])

with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.25")
    s.source("influxDBv1", cfg("0.0.26"))
    s.sweep()
    (s.stub / "prs.json").write_text("[]")  # PR gone, branch left behind
    head = s.branches()
    r = s.sweep()
    check("branch without an open PR: PR opened again from the same branch",
          r["rc"] == 0 and len(s.prs()) == 1 and s.branches() == head, r["log"])

with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.25")
    s.source("influxDBv1", cfg("0.0.26"))
    (s.stub / "prs.json").write_text(json.dumps(
        [{"head": "ci/store-pull-influxdb-0.0.26", "title": "x", "fork": True}]))
    r = s.sweep()
    check("a fork's PR with the same branch name does not suppress ours",
          r["rc"] == 0 and len(s.prs()) == 2, r["log"])

with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.25")
    s.source("influxDBv1", cfg("0.0.26"))
    s.source("ga_tailscale", cfg("0.0.26"))
    r = s.sweep()
    check("two add-ons moved: one PR each",
          r["rc"] == 0 and sorted(p["head"] for p in s.prs()) ==
          ["ci/store-pull-influxdb-0.0.26", "ci/store-pull-tailscale-0.0.26"]
          and s.git(s.bare, "diff", "--name-only", "main",
                    "ci/store-pull-tailscale-0.0.26").split() == ["tailscale/config.yaml"], r["log"])

with tempfile.TemporaryDirectory() as td:
    s = Store(td, "0.0.26")
    r = s.sweep()
    check("in sync: nothing", r["rc"] == 0 and not s.prs() and not s.branches(), r["log"])

if ran != EXPECTED_CHECKS:
    print(f"FAIL: {ran} checks ran, {EXPECTED_CHECKS} declared")
    sys.exit(2)
print(f"{ran - len(failed)}/{ran} passed")
sys.exit(1 if failed else 0)
