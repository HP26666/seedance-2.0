#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


ALLOWED_REPOSITORY = "HP26666/seedance-2.0"
ALLOWED_ORIGIN = "https://github.com/HP26666/seedance-2.0.git"
BLOCKED_REPOSITORY = "Emily2040/seedance-2.0"
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".wav", ".mp3", ".png", ".jpg", ".jpeg", ".webp"}


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def verify() -> str:
    origin = git("remote", "get-url", "--push", "origin")
    upstream = git("remote", "get-url", "--push", "upstream")
    branch = git("branch", "--show-current")
    if origin.rstrip("/") != ALLOWED_ORIGIN.rstrip("/"):
        raise RuntimeError(f"origin push URL must be {ALLOWED_ORIGIN}, got {origin}")
    if "Emily2040" in upstream or upstream.rstrip("/").endswith(BLOCKED_REPOSITORY):
        raise RuntimeError("upstream push is still enabled")
    if branch != "jiayi-dev" and not branch.startswith("codex/"):
        raise RuntimeError(
            f"release branch must be jiayi-dev or start with codex/: {branch}"
        )
    staged = [Path(line) for line in git("diff", "--cached", "--name-only").splitlines() if line]
    forbidden = []
    for path in staged:
        normalized = path.as_posix()
        if normalized == "AGENTS.md" or normalized.startswith(".memory/") or path.suffix.lower() in MEDIA_SUFFIXES:
            forbidden.append(normalized)
    if forbidden:
        raise RuntimeError("forbidden staged files: " + ", ".join(forbidden))
    return branch


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish only to HP26666's fork")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--create-pr", action="store_true")
    parser.add_argument("--title", default="Harden video production workflow")
    parser.add_argument("--body", default="Implements the accepted video workflow hardening plan.")
    args = parser.parse_args()
    try:
        branch = verify()
        print(f"fork-only verification passed for {branch}")
        if args.push:
            subprocess.run(["git", "push", "-u", "origin", branch], check=True)
        if args.create_pr:
            subprocess.run(
                [
                    "gh",
                    "pr",
                    "create",
                    "--repo",
                    ALLOWED_REPOSITORY,
                    "--base",
                    "main",
                    "--head",
                    branch,
                    "--title",
                    args.title,
                    "--body",
                    args.body,
                ],
                check=True,
            )
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"publish blocked: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
