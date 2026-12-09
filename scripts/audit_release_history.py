"""Offline release preflight. Report paths/categories, never matched values."""
import argparse
from collections import defaultdict
import json
from pathlib import PurePosixPath
import re
import subprocess


def git(*args):
    return subprocess.check_output(("git", *args))


PATTERNS = {
    "token/key": rb"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[A-Z0-9]{16}",
    "VIN candidate": rb"\b(?=[A-HJ-NPR-Z0-9]{17}\b)(?=[A-HJ-NPR-Z0-9]*[0-9])(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b",
    "location/IP candidate": rb"\b(?:192\.168|10\.[0-9]{1,3}|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}\b|(?i:latitude|longitude|latitud|longitud)[\"']?\s*[:=]\s*-?[0-9]{1,3}\.[0-9]{3,}",
    "plate candidate": rb"\b[A-Z]{2}[ -]?[0-9]{3}[ -]?[A-Z]{2}\b|\b[A-Z]{3}[ -]?[0-9]{3,4}\b",
    "private infrastructure candidate": rb"(?i)\b(?:[A-Za-z0-9-]+\.)+(?:local|lan|internal|home\.arpa)\b|/(?:opt/data|home|workspace)/[a-zA-Z0-9_-]+",
}
FORBIDDEN = {".db", ".sqlite", ".sqlite3", ".har", ".apk", ".log", ".pem", ".key", ".zip", ".gz", ".patch", ".bundle"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ref", nargs="+", help="Exact refs intended for publication")
    refs = parser.parse_args().ref
    commits = git("rev-list", *refs, "--").decode().splitlines()
    if not commits:
        raise SystemExit("No commits")
    paths_by_blob = defaultdict(set)
    findings = defaultdict(set)
    for commit in commits:
        message = git("show", "-s", "--format=%B", commit)
        for category, pattern in PATTERNS.items():
            if re.search(pattern, message):
                findings[category].add(f"commit message {commit[:12]}")
        for record in git("ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
            if not record:
                continue
            meta, name = record.split(b"\t", 1)
            mode, kind, oid = meta.split()
            path = name.decode("utf-8", "backslashreplace")
            if kind != b"blob" or mode == b"120000":
                findings["submodule/symlink"].add(path)
            else:
                paths_by_blob[oid].add(path)
    for oid, paths in paths_by_blob.items():
        content = git("cat-file", "blob", oid.decode("ascii"))
        for path in paths:
            parts = PurePosixPath(path)
            if (parts.suffix in FORBIDDEN or set(parts.parts) & {".storage", "private", "work"}
                    or parts.name in {".env", "secrets.yaml", "onstar_uy_private.json"}):
                findings["private artifact candidate"].add(path)
            if parts.name == "app_client.json" and json.loads(content).get("client_secret"):
                findings["nonempty application signing key"].add(path)
            if b"\0" in content:
                findings["binary needs visual/metadata review"].add(path)
                continue
            for category, pattern in PATTERNS.items():
                if re.search(pattern, content):
                    findings[category].add(path)
    print(f"{len(commits)} commits, {len(paths_by_blob)} unique blobs")
    for category, paths in sorted(findings.items()):
        print(f"{category}: {', '.join(sorted(paths))}")
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
