#!/usr/bin/env python3
"""Verify infra/github/action-pins.json against the real upstream repositories (needs network and an authenticated `gh`).

For every pinned action it asks GitHub for the tag, follows annotated tags to the commit, and fails unless the commit SHA
equals the pin and `git/commits/<sha>` exists upstream. For container images it asks the registry for the digest of the tag
(skip with --skip-images). Run it before merging any change to a pin, and as part of activation review.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import urllib.request

PINS = Path(__file__).with_name("action-pins.json")


def gh(path: str) -> dict:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def tag_commit(repo: str, tag: str) -> str:
    ref = gh(f"repos/{repo}/git/ref/tags/{tag}")["object"]
    while ref["type"] == "tag":  # annotated tag -> follow to the commit
        ref = gh(f"repos/{repo}/git/tags/{ref['sha']}")["object"]
    if ref["type"] != "commit":
        raise SystemExit(f"{repo}@{tag} does not point at a commit")
    return ref["sha"]


def registry_digest(name: str) -> str:
    repo, tag = name.split(":")
    token = json.load(urllib.request.urlopen(
        f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/{repo}:pull"))["token"]
    request = urllib.request.Request(
        f"https://registry-1.docker.io/v2/library/{repo}/manifests/{tag}", method="HEAD",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"})
    return urllib.request.urlopen(request).headers["Docker-Content-Digest"]


def main() -> int:
    pins = json.loads(PINS.read_text())
    failures = 0
    for repo, pin in pins["actions"].items():
        actual = tag_commit(repo, pin["tag"])
        gh(f"repos/{repo}/git/commits/{pin['sha']}")  # raises if the commit does not exist upstream
        ok = actual == pin["sha"]
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {repo}@{pin['tag']} -> {actual} (pinned {pin['sha']})")
    if "--skip-images" not in sys.argv:
        for name, pin in pins["images"].items():
            actual = registry_digest(name)
            ok = actual == pin["digest"]
            failures += not ok
            print(f"{'OK  ' if ok else 'DRIFT'} image {name} -> {actual} (pinned {pin['digest']})")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
