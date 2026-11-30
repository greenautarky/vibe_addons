#!/usr/bin/env python3
"""Version-immutability gate for add-on image publishes.

An add-on version number must mean ONE build. Before a publish builds or pushes,
this refuses when any immutable tag it is about to push already exists in the
registry. Moving tags (`:latest`, branch and `sha-*` tags) are not checked: they
may move, and they move only when a new version is pushed.

Input is the tag list `docker/metadata-action` resolved for the leg (one
`<image>:<tag>` per line), so the check covers exactly what the push would write,
per image (= per arch). The immutable tags among them are:
  * the add-on version (`--version`), and
  * on a git-tag event (`--ref-type tag`), the tag named by `--ref-name`.
A push that carries neither (a branch build) writes no release tag: reported, exit 0.

Exit codes
  0  every immutable tag is free (or the push writes none)
  1  at least one immutable tag already exists: bump the version
  2  could not decide (no credentials, token/registry error, bad input) -> FAIL CLOSED

Auth: GHCR_USER + GHCR_TOKEN (the workflow's GITHUB_TOKEN). Required, because an
anonymous 404 can also mean "private package" -- an authenticated 404 is
"package or tag absent", an authenticated 403 is "no access" (exit 2).
Test hook: GA_REGISTRY overrides https://ghcr.io (fixtures use a local server).
"""
import argparse, base64, json, os, sys, time, urllib.error, urllib.parse, urllib.request

ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


def err(msg):
    print(f"::error::{msg}")


def http(url, headers, tries=3):
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return e.code, e.read()
            last = f"HTTP {e.code}"
        except Exception as e:  # network / DNS / timeout
            last = f"{type(e).__name__}: {e}"
        time.sleep(0.2 * (i + 1))
    raise RuntimeError(last)


def split_ref(line):
    ref = line.strip()
    if not ref:
        return None
    if "@" in ref or ref.rfind(":") < ref.rfind("/") or ":" not in ref:
        raise ValueError(f"tag line without a :tag: {ref!r}")
    img, tag = ref.rsplit(":", 1)
    host, _, repo = img.partition("/")
    if not repo or "." not in host:
        raise ValueError(f"not a registry/repo image reference: {ref!r}")
    return host, repo, tag


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", required=True, help="newline-separated image:tag list (metadata-action output)")
    ap.add_argument("--version", required=True, help="add-on version from config.yaml")
    ap.add_argument("--ref-type", default="branch")
    ap.add_argument("--ref-name", default="")
    a = ap.parse_args(argv)

    if not a.version.strip():
        err("empty --version: refusing to decide (fail closed)")
        return 2
    try:
        refs = [r for r in map(split_ref, a.tags.splitlines()) if r]
    except ValueError as e:
        err(str(e))
        return 2
    if not refs:
        err("no tags to check (metadata-action resolved none): refusing to decide (fail closed)")
        return 2

    immutable = [r for r in refs if r[2] == a.version or (a.ref_type == "tag" and a.ref_name and r[2] == a.ref_name)]
    if not immutable:
        print(f"This push writes no release tag (tags: {', '.join(r[2] for r in refs)}; version {a.version} "
              f"is not among them): nothing to protect, not a release.")
        return 0

    user, token = os.environ.get("GHCR_USER", ""), os.environ.get("GHCR_TOKEN", "")
    if not user or not token:
        err("GHCR_USER/GHCR_TOKEN not set: cannot query the registry authenticated (fail closed)")
        return 2
    base = os.environ.get("GA_REGISTRY", "https://ghcr.io").rstrip("/")
    basic = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()

    taken, free = [], []
    for host, repo, tag in immutable:
        try:
            st, body = http(f"{base}/token?service={host}&scope=repository:{urllib.parse.quote(repo, safe='/')}:pull",
                            {"Authorization": basic})
            if st != 200:
                err(f"registry token request for {repo} returned HTTP {st}: cannot decide (fail closed)")
                return 2
            bearer = json.loads(body).get("token", "")
            if not bearer:
                err(f"registry token response for {repo} had no token: cannot decide (fail closed)")
                return 2
            st, _ = http(f"{base}/v2/{repo}/manifests/{urllib.parse.quote(tag)}",
                         {"Authorization": f"Bearer {bearer}", "Accept": ACCEPT})
        except Exception as e:
            err(f"registry unreachable while checking {repo}:{tag} ({e}): cannot decide (fail closed)")
            return 2
        if st == 200:
            taken.append(f"{host}/{repo}:{tag}")
        elif st == 404:
            free.append(f"{host}/{repo}:{tag}")
        else:
            err(f"unexpected HTTP {st} for {repo}:{tag} (403 = token has no read access to the package): "
                f"cannot decide (fail closed)")
            return 2

    for f in free:
        print(f"free:   {f}")
    if taken:
        for t in taken:
            print(f"EXISTS: {t}")
        err(f"version {a.version} is already published ({', '.join(taken)}). A version must mean one build: "
            f"bump `version:` in the add-on's config.yaml and re-run. Nothing was built or pushed.")
        return 1
    print(f"OK: every release tag ({', '.join(free)}) is unpublished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
