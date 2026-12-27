"""Find competing RECORD claims under one Python site-packages directory."""
import argparse
import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


def kind(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError(f"Link or reparse point: {path.name}")
    return info.st_mode


def relative(root, name):
    if not name or "\0" in name:
        raise ValueError("Invalid RECORD path")
    path = Path(name)
    if os.name == "nt":
        if path.anchor and not path.is_absolute():
            raise ValueError("Ambiguous Windows path")
        for part in path.parts[bool(path.anchor):]:
            if part != ".." and (":" in part or part.endswith((" ", ".")) or
                                 re.fullmatch(r"(?i)(con|nul|aux|prn|com\d|lpt\d)(\..*)?", part)):
                raise ValueError("Unsupported Windows path")
    full = Path(os.path.abspath(root / path))
    if full == root:
        raise ValueError("RECORD entry points to the root")
    try:
        return full.relative_to(root)
    except ValueError:
        return None


def read_claims(root):
    claims = {}
    skipped = count = 0
    for folder in sorted(root.iterdir()):
        if not folder.name.endswith(".dist-info"):
            continue
        record = folder / "RECORD"
        if not stat.S_ISDIR(kind(folder)) or not stat.S_ISREG(kind(record)):
            raise ValueError(f"Expected a RECORD file in {folder.name}")
        count += 1
        with record.open(encoding="utf-8", newline="") as stream:
            for row in csv.reader(stream, strict=True):
                if len(row) != 3:
                    raise ValueError(f"Invalid RECORD row in {folder.name}")
                name, digest, _ = row
                path = relative(root, name)
                if path is None:
                    skipped += 1
                    continue
                owners = claims.setdefault(path, {})
                if folder.name in owners:
                    raise ValueError(f"Repeated path in {folder.name}: {path}")
                if digest.startswith("sha256=") and not re.fullmatch(r"sha256=[A-Za-z0-9_-]{43}", digest):
                    raise ValueError(f"Invalid SHA-256 field in {folder.name}")
                owners[folder.name] = digest
    if not count:
        raise ValueError("No .dist-info directories found")
    return claims, count, skipped


def fingerprint(root, path):
    current = root
    try:
        for part in path.parts:
            current = current / part
            mode = kind(current)
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected a regular file: {path}")
        digest = hashlib.sha256()
        with current.open("rb") as stream:
            for block in iter(lambda: stream.read(131072), b""):
                digest.update(block)
        return "sha256=" + base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")
    except FileNotFoundError:
        return None


def scan(directory):
    root = Path(directory).resolve(strict=True)
    claims, count, skipped = read_claims(root)
    overlaps = []
    for path, owners in sorted(claims.items()):
        if len(owners) < 2:
            continue
        actual = fingerprint(root, path)
        statuses = {}
        for owner, expected in owners.items():
            if actual is None:
                status = "missing"
            elif not expected.startswith("sha256="):
                status = "unknown"
            else:
                status = "match" if actual == expected else "different"
            statuses[owner] = status
        overlaps.append(dict(path=path.as_posix(), owners=statuses))
    return dict(records=count, external_rows=skipped, overlaps=overlaps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", help="one trusted site-packages directory")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = scan(args.directory)
    except (OSError, ValueError, RuntimeError, csv.Error) as exc:
        print(ascii(str(exc)), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for item in report["overlaps"]:
            print(ascii(item["path"]))
            for owner, status in item["owners"].items():
                print(" ", status, ascii(owner))
        print("Records:", report["records"], "External rows:", report["external_rows"],
              "Overlaps:", len(report["overlaps"]))
    return int(bool(report["overlaps"]))


if __name__ == "__main__":
    sys.exit(main())
