"""Find competing RECORD claims under one Python site-packages directory."""
import argparse
import base64
import configparser
import csv
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import zipfile
import zlib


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


def add_commands(commands, data, source, incoming):
    parser = configparser.ConfigParser(delimiters=("=",), interpolation=None)
    parser.optionxform = str
    parser.read_string(data.decode("utf-8"), source=source)
    if parser.defaults():
        raise ValueError("Unexpected entry point defaults")
    for section in ("console_scripts", "gui_scripts"):
        if parser.has_section(section):
            for name, target in parser.items(section):
                if not target or any(c in name for c in "/\\\0"):
                    raise ValueError(f"Invalid command declaration in {source}")
                key = os.path.normcase(name)
                commands.setdefault(key, []).append(dict(
                    name=name, source=source, incoming=incoming, group=section, target=target))


def command_conflicts(commands, preview):
    return [dict(command=name, declarations=items)
            for name, items in sorted(commands.items())
            if len(items) > 1 and (not preview or any(i["incoming"] for i in items))]


def project(folder):
    name, _, version = folder.removesuffix(".dist-info").rpartition("-")
    if not name or not version:
        raise ValueError(f"Expected a versioned metadata directory: {folder}")
    return re.sub(r"[-_.]+", "-", name.lower())


def upgrade_commands(commands, installed, incoming, removed):
    """Retain final declarations and flag names an outgoing owner could delete."""
    risks = []
    for key, entries in sorted(commands.items()):
        active = [e for e in entries if e["incoming"] or e["source"] not in removed]
        commands[key] = active
        if not active:
            continue
        new = {incoming[e["source"]] for e in active if e["incoming"]}
        losing = [e for e in entries if not e["incoming"] and e["source"] in removed
                  and installed[e["source"]] not in new]
        if losing:
            risks.append(dict(command=key, outgoing=losing, active=active))
    return risks


def record_status(root, folder):
    record = folder / "RECORD"
    try:
        if not stat.S_ISDIR(kind(folder)) or not stat.S_ISREG(kind(record)):
            return "wrong-type"
    except FileNotFoundError:
        return "missing"
    except ValueError:
        return "linked"
    except OSError:
        return "unreadable"
    count = 0
    listed = False
    try:
        with record.open(encoding="utf-8", newline="") as stream:
            for row in csv.reader(stream, strict=True):
                if len(row) != 3 or not row[0] or "\0" in row[0]:
                    return "invalid-row"
                count += 1
                if relative(root, row[0]) == Path(folder.name, "RECORD"):
                    listed = True
    except (UnicodeError, csv.Error):
        return "invalid-format"
    except ValueError:
        return "unsupported-path"
    except OSError:
        return "unreadable"
    if not count:
        return "empty"
    return None if listed else "self-unlisted"


def metadata_folders(directory):
    root = Path(directory).resolve(strict=True)
    folders = sorted(p for p in root.iterdir() if p.name.endswith(".dist-info"))
    if not folders:
        raise ValueError("No .dist-info entries found")
    return root, folders


def duplicate_projects(directory):
    _, folders = metadata_folders(directory)
    groups = {}
    for folder in folders:
        if not stat.S_ISDIR(kind(folder)):
            raise ValueError(f"Expected metadata directory: {folder.name}")
        key = project(folder.name)
        if not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", key, re.ASCII):
            raise ValueError(f"Invalid project name: {folder.name}")
        groups.setdefault(key, []).append(folder.name)
    conflicts = [dict(project=key, owners=sorted(names))
                 for key, names in sorted(groups.items()) if len(names) > 1]
    return dict(distributions=len(folders), duplicate_projects=conflicts)


def record_gaps(directory):
    root, folders = metadata_folders(directory)
    gaps = []
    for folder in folders:
        status = record_status(root, folder)
        if status:
            gaps.append(dict(owner=folder.name, status=status))
    return dict(distributions=len(folders), record_gaps=gaps)


def read_claims(root, commands=None, scripts=None, script_claims=None, projects=None):
    claims = {}
    skipped = count = 0
    for folder in sorted(root.iterdir()):
        if not folder.name.endswith(".dist-info"):
            continue
        record = folder / "RECORD"
        if not stat.S_ISDIR(kind(folder)) or not stat.S_ISREG(kind(record)):
            raise ValueError(f"Expected a RECORD file in {folder.name}")
        count += 1
        if projects is not None:
            key = project(folder.name)
            if key in projects.values():
                raise ValueError(f"Multiple installed versions of {key}")
            projects[folder.name] = key
        if commands is not None:
            points = folder / "entry_points.txt"
            try:
                mode = kind(points)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(mode):
                    raise ValueError(f"Invalid entry points file in {folder.name}")
                add_commands(commands, points.read_bytes(), folder.name, False)
        with record.open(encoding="utf-8", newline="") as stream:
            for row in csv.reader(stream, strict=True):
                if len(row) != 3:
                    raise ValueError(f"Invalid RECORD row in {folder.name}")
                name, digest, _ = row
                path = relative(root, name)
                bucket = claims
                if path is None:
                    skipped += 1
                    if scripts is None:
                        continue
                    destination = Path(os.path.abspath(root / name))
                    if destination.parent != scripts:
                        continue
                    path = destination.relative_to(scripts)
                    bucket = script_claims
                owners = bucket.setdefault(path, {})
                if folder.name in owners:
                    raise ValueError(f"Repeated path in {folder.name}: {path}")
                if digest.startswith("sha256=") and not re.fullmatch(r"sha256=[A-Za-z0-9_-]{43}", digest):
                    raise ValueError(f"Invalid SHA-256 field in {folder.name}")
                owners[folder.name] = digest
    if not count:
        raise ValueError("No .dist-info directories found")
    return claims, count, skipped


def stream_hash(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(131072), b""):
        digest.update(block)
    return "sha256=" + base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")


def fingerprint(root, path, *, hash_file=True):
    current = root
    try:
        for index, part in enumerate(path.parts):
            current = current / part
            mode = kind(current)
            if index + 1 < len(path.parts) and not stat.S_ISDIR(mode):
                raise ValueError(f"Expected a directory: {current.name}")
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected a regular file: {path}")
        if not hash_file:
            return True
        with current.open("rb") as stream:
            return stream_hash(stream)
    except FileNotFoundError:
        return None


def destinations(archive, commands=None, label=None, projects=None):
    metadata = [name.split("/")[0] for name in archive.namelist()
                if name.count("/") == 1 and name.endswith(".dist-info/WHEEL")]
    if len(metadata) != 1:
        raise ValueError("Expected one wheel metadata directory")
    if projects is not None:
        key = project(metadata[0])
        if key in projects.values():
            raise ValueError(f"Multiple incoming wheels for {key}")
        projects[label] = key
    data = metadata[0][:-len(".dist-info")] + ".data"
    for entry in archive.infolist():
        name = entry.orig_filename
        if not name or "\0" in name or "\\" in name or ":" in name:
            raise ValueError("Unsupported wheel member name")
        if name.endswith("/"):
            continue
        parts = name.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("Invalid wheel path")
        if parts[0].endswith(".data"):
            if parts[0] != data or len(parts) < 3:
                raise ValueError("Unexpected wheel data directory")
            if parts[1] in ("scripts", "headers", "data"):
                yield None, entry
                continue
            if parts[1] not in ("purelib", "platlib"):
                raise ValueError("Unknown wheel installation scheme")
            parts = parts[2:]
        if stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
            raise ValueError("Expected regular wheel members")
        if commands is not None and name == metadata[0] + "/entry_points.txt":
            add_commands(commands, archive.read(entry), label, True)
        yield Path(*parts), entry


def script_preview(wheels, target):
    """Compare wheel script destinations without applying the host's path rules."""
    groups = {}
    labels = set()
    skipped = 0

    def add(path, kind):
        key = path if target == "posix" else path.casefold()
        groups.setdefault(key, []).append(dict(path=path, source=label, kind=kind))

    for wheel in wheels:
        label = Path(wheel).name
        if label in labels:
            raise ValueError("Use distinct wheel filenames")
        labels.add(label)
        commands = {}
        scripts = []
        with zipfile.ZipFile(wheel) as archive:
            for path, entry in destinations(archive, commands, label):
                if path is None:
                    _, scheme, relative_name = entry.filename.split("/", 2)
                    if scheme == "scripts":
                        if stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
                            raise ValueError("Expected regular script files")
                        scripts.append(relative_name)
        names = set()
        for entries in commands.values():
            for declaration in entries:
                name = declaration["name"]
                names.add(name)
                add(name + (".exe" if target == "windows" else ""), declaration["group"])
        for script in scripts:
            # pip drops legacy wrappers by exact entry point name within this wheel.
            basename = script.rsplit("/", 1)[-1]
            candidate = re.sub(r"(?i)(?:\.exe|-script\.py|\.pya)\Z", "", basename)
            if candidate in names:
                skipped += 1
                continue
            add(script, "scripts")
    conflicts = [dict(destination=key, providers=items)
                 for key, items in sorted(groups.items()) if len(items) > 1]
    return dict(script_target=target, skipped_wrappers=skipped,
                script_files=sum(map(len, groups.values())), script_conflicts=conflicts)


def source_claims(claims, pending=None, removed=()):
    """Compare source module and package claims under one import root."""
    modules, packages = {}, {}
    for group, skip in ((claims, set(removed)), (pending or {}, set())):
        for path, entries in group.items():
            if path.suffix != ".py":
                continue
            package = path.name == "__init__.py"
            parts = path.parent.parts if package else path.with_suffix("").parts
            if not parts or not all(part.isidentifier() for part in parts):
                continue
            owners = set(entries) - skip
            if owners:
                bucket = packages if package else modules
                bucket.setdefault(".".join(parts), set()).update(owners)
    return modules, packages


def check_imports(report, shadows, namespaces, claims, pending=None, removed=()):
    if not (shadows or namespaces):
        return
    modules, packages = source_claims(claims, pending, removed)
    if shadows:
        report["import_shadows"] = _compare_sources(modules, packages)
    if namespaces:
        rows = report["namespace_blockers"] = []
        for name in sorted(set(namespaces)):
            parts = name.split(".")
            for depth in range(1, len(parts) + 1):
                prefix = ".".join(parts[:depth])
                for sources, suffix in ((packages, "/__init__.py"), (modules, ".py")):
                    if prefix in sources:
                        rows.append(dict(namespace=name, path=prefix.replace(".", "/") + suffix,
                                         owners=sorted(sources[prefix])))


def import_shadows(claims, pending=None, removed=()):
    return _compare_sources(*source_claims(claims, pending, removed))


def _compare_sources(modules, packages):
    rows = []
    for name in sorted(modules.keys() & packages.keys()):
        if len(modules[name] | packages[name]) < 2:
            continue
        base = name.replace(".", "/")
        rows.append(dict(name=name, package=base + "/__init__.py", module=base + ".py",
                         package_owners=sorted(packages[name]), module_owners=sorted(modules[name])))
    return rows


def preflight(directory, wheels, commands=None, upgrade=False, shadows=False, namespaces=()):
    root = Path(directory).resolve(strict=True) if directory else None
    if upgrade and (not root or not wheels):
        raise ValueError("--upgrade needs an installation and incoming wheels")
    installed = {} if upgrade else None
    incoming = {} if upgrade else None
    claims, count, skipped = read_claims(root, commands, projects=installed) if root else ({}, 0, 0)
    pending = {}
    excluded = 0
    rows = []
    dropped = []
    with ExitStack() as stack:
        names = set()
        for wheel in wheels:
            label = Path(wheel).name
            if label in names:
                raise ValueError("Use distinct wheel filenames")
            names.add(label)
            archive = stack.enter_context(zipfile.ZipFile(wheel))
            for path, entry in destinations(archive, commands, label, incoming):
                if path is None:
                    excluded += 1
                    continue
                if relative(root or Path.cwd(), str(path)) != path:
                    raise ValueError("Ambiguous wheel destination")
                group = pending.setdefault(path, {})
                if label in group:
                    raise ValueError(f"Duplicate wheel destination: {path}")
                group[label] = (archive, entry)

        if upgrade:
            replacing = set(incoming.values())
            removed = {owner for owner, key in installed.items() if key in replacing}
            if commands is not None:
                risks = upgrade_commands(commands, installed, incoming, removed)
            for path, owners in sorted(claims.items()):
                if path in pending or len(owners) < 2:
                    continue
                old = removed.intersection(owners)
                if old and len(old) < len(owners):
                    dropped.append(dict(path=path.as_posix(), removed=sorted(old),
                                        remaining=sorted(set(owners) - old)))

        for path, group in sorted(pending.items()):
            if any(parent in pending for parent in path.parents):
                raise ValueError(f"File blocks wheel directory: {path}")
            owners = sorted(claims.get(path, {}))
            if upgrade:
                new_projects = {incoming[label] for label in group}
                if len(owners) == len(group) == 1 and installed[owners[0]] in new_projects:
                    continue
            actual = fingerprint(root, path) if root else None
            if not owners and actual is None and len(group) == 1:
                continue
            hashes = set()
            if actual is not None:
                hashes.add(actual)
            for archive, entry in group.values():
                with archive.open(entry) as stream:
                    hashes.add(stream_hash(stream))
            state = "different" if len(hashes) > 1 else "same"
            if actual is None and len(group) == 1:
                state = "missing"
            rows.append(dict(path=path.as_posix(), installed=owners, incoming=sorted(group),
                             present=actual is not None if root else None, content=state))
            if upgrade:
                rows[-1]["transferred_from"] = [owner for owner in owners
                    if owner in removed and installed[owner] not in new_projects]
    report = dict(records=count, external_rows=skipped, excluded_members=excluded, overlaps=rows)
    check_imports(report, shadows, namespaces, claims, pending, removed if upgrade else ())
    if upgrade:
        report.update(replaced=sorted(removed), dropped_shared=dropped)
        if commands is not None:
            report["command_removal_risks"] = risks
    return report


def compare_claims(root, claims):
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
    return overlaps


def missing_singles(root, claims, skip_cache=False):
    missing = []
    for path, owners in sorted(claims.items()):
        if len(owners) != 1 or (skip_cache and path.suffix.lower() in (".pyc", ".pyo")):
            continue
        if fingerprint(root, path, hash_file=False) is None:
            missing.append(dict(path=path.as_posix(), owner=next(iter(owners))))
    return missing


def verify_singles(root, claims):
    changed, missing = [], []
    checked = unsupported = 0
    for path, owners in sorted(claims.items()):
        if len(owners) != 1 or path.suffix.lower() in (".pyc", ".pyo"):
            continue
        owner, expected = next(iter(owners.items()))
        supported = expected.startswith("sha256=")
        actual = fingerprint(root, path, hash_file=supported)
        if actual is None:
            missing.append(dict(path=path.as_posix(), owner=owner))
        elif not supported:
            unsupported += 1
        else:
            checked += 1
            if actual != expected:
                changed.append(dict(path=path.as_posix(), owner=owner))
    return dict(changed_files=changed, missing_files=missing,
                verified_files=checked, unverified_files=unsupported)


def scan(directory, commands=None, scripts_dir=None, missing=False, shadows=False, namespaces=(),
         verify=False):
    root = Path(directory).resolve(strict=True)
    scripts = Path(scripts_dir).resolve(strict=True) if scripts_dir is not None else None
    if scripts is not None:
        if not scripts.is_dir() or scripts == root or root in scripts.parents:
            raise ValueError("Expected a scripts directory outside the site directory")
    script_claims = {}
    claims, count, skipped = read_claims(root, commands, scripts, script_claims)
    report = dict(records=count, external_rows=skipped, overlaps=compare_claims(root, claims))
    check_imports(report, shadows, namespaces, claims)
    if scripts is not None:
        report["script_overlaps"] = compare_claims(scripts, script_claims)
        report["missing_scripts"] = missing_singles(scripts, script_claims)
    if verify:
        report.update(verify_singles(root, claims))
    elif missing:
        report["missing_files"] = missing_singles(root, claims, skip_cache=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", help="one trusted site-packages directory")
    parser.add_argument("--wheel", action="append", help="preview incoming wheel files, repeatable")
    parser.add_argument("--upgrade", action="store_true",
                        help="preview replacement of installed projects by same-name wheels")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--import-shadows", action="store_true",
                        help="find Python packages shadowing same-name source modules")
    parser.add_argument("--expect-namespace", action="append", metavar="NAME",
                        help="flag source files preventing an implicit namespace, repeatable")
    parser.add_argument("--commands", action="store_true",
                        help="also compare console and GUI script declarations")
    parser.add_argument("--script-target", choices=("posix", "posix-insensitive", "windows"),
                        help="only compare wheel scripts and generated launcher filenames")
    parser.add_argument("--scripts-dir", help="check installed RECORD overlaps in Scripts or bin")
    parser.add_argument("--verify-singles", action="store_true",
                        help="include --missing and compare SHA-256 for single-owner site files")
    parser.add_argument("--missing", action="store_true",
                        help="check missing single-owner site files except .pyc and .pyo")
    inventory = parser.add_mutually_exclusive_group()
    inventory.add_argument("--duplicate-projects", action="store_true",
                           help="group installed dist-info folders by normalized project name")
    inventory.add_argument("--record-gaps", action="store_true",
                        help="only inventory absent or incomplete installed RECORD files")
    args = parser.parse_args()
    if args.verify_singles and (args.wheel or args.record_gaps or not args.directory):
        parser.error("--verify-singles requires an installed scan without wheels or --record-gaps")
    if args.record_gaps or args.duplicate_projects:
        if (not args.directory or args.wheel or args.upgrade or args.commands or args.verify_singles
                or args.scripts_dir is not None or args.missing or args.import_shadows
                or args.expect_namespace or args.script_target):
            parser.error("inventory takes one site directory and optional --json")
    if args.upgrade and not (args.directory and args.wheel):
        parser.error("--upgrade requires a site directory and --wheel")
    if (args.scripts_dir is not None or args.missing) and args.wheel:
        parser.error("--scripts-dir and --missing require an installed scan without wheels")
    namespaces = args.expect_namespace or []
    if any(not part.isidentifier() for name in namespaces for part in name.split(".")):
        parser.error("--expect-namespace needs a dotted Python name")
    if args.script_target and (not args.wheel or args.directory or args.commands
                               or args.import_shadows or namespaces):
        parser.error("--script-target requires only wheels without command or import checks")
    if not args.script_target and not args.directory and len(args.wheel or []) < (1 if namespaces else 2):
        parser.error("Supply a site directory or at least two wheels (one with --expect-namespace)")
    try:
        commands = {} if args.commands else None
        if args.duplicate_projects:
            report = duplicate_projects(args.directory)
        elif args.record_gaps:
            report = record_gaps(args.directory)
        elif args.script_target:
            report = script_preview(args.wheel, args.script_target)
        elif args.wheel:
            report = preflight(args.directory, args.wheel, commands, args.upgrade, args.import_shadows, namespaces)
        else:
            report = scan(args.directory, commands, args.scripts_dir, args.missing, args.import_shadows, namespaces,
                          args.verify_singles)
        if args.commands:
            report["command_conflicts"] = command_conflicts(commands, args.wheel)
    except (OSError, ValueError, RuntimeError, csv.Error, zipfile.BadZipFile,
            configparser.Error, zlib.error, EOFError) as exc:
        print(ascii(str(exc)), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.duplicate_projects:
        for group in report["duplicate_projects"]:
            print(group["project"], ascii(group["owners"]))
        print("Distributions:", report["distributions"], "Duplicates:", len(report["duplicate_projects"]))
    elif args.record_gaps:
        for gap in report["record_gaps"]:
            print(gap["status"], ascii(gap["owner"]))
        print("Distributions:", report["distributions"], "Gaps:", len(report["record_gaps"]))
    elif args.script_target:
        for conflict in report["script_conflicts"]:
            print("Script collision:", ascii(conflict["destination"]))
            for item in conflict["providers"]:
                print(" ", item["kind"], ascii(item["path"]), ascii(item["source"]))
        print("Script files:", report["script_files"], "Skipped wrappers:", report["skipped_wrappers"])
    else:
        if args.upgrade:
            print("Replacing:", ascii(report["replaced"]))
            for item in report["dropped_shared"]:
                print("Dropped shared path:", ascii(item["path"]), "removed:", ascii(item["removed"]),
                      "remaining:", ascii(item["remaining"]))
        if args.verify_singles:
            print("Single-owner hashes compared:", report["verified_files"],
                  "Without supported hash:", report["unverified_files"])
            for item in report["changed_files"]:
                print("changed", ascii(item["path"]), ascii(item["owner"]))
        for item in report.get("missing_files", []):
            print("Missing file:", ascii(item["path"]), ascii(item["owner"]))
        for item in report.get("missing_scripts", []):
            print("Missing script:", ascii(item["path"]), ascii(item["owner"]))
        for item in report.get("script_overlaps", []):
            print("Script:", ascii(item["path"]))
            for owner, status in item["owners"].items():
                print(" ", status, ascii(owner))
        if args.scripts_dir is not None:
            print("Script overlaps:", len(report["script_overlaps"]))
        for risk in report.get("command_removal_risks", []):
            print("Command removal risk:", ascii(risk["command"]))
            for role in ("outgoing", "active"):
                for item in risk[role]:
                    print(" ", role, ascii(item["source"]), ascii(item["name"]),
                          "->", ascii(item["target"]))
        for conflict in report.get("command_conflicts", []):
            print("Command:", ascii(conflict["command"]))
            for item in conflict["declarations"]:
                print(" ", ascii(item["source"]), item["group"], ascii(item["name"]),
                      "->", ascii(item["target"]))
        for item in report.get("namespace_blockers", []):
            print("Namespace:", ascii(item["namespace"]), "blocked by", ascii(item["path"]),
                  ascii(item["owners"]))
        for item in report.get("import_shadows", []):
            print("Import:", ascii(item["name"]))
            print("  package", ascii(item["package"]), ascii(item["package_owners"]))
            print("  shadows", ascii(item["module"]), ascii(item["module_owners"]))
        for item in report["overlaps"]:
            print(ascii(item["path"]))
            if args.wheel:
                if item.get("transferred_from"):
                    print("  Ownership transfer from:", ascii(item["transferred_from"]))
                print(" ", item["content"], "installed:", ascii(item["installed"]),
                      "incoming:", ascii(item["incoming"]), "present:", item["present"])
                continue
            for owner, status in item["owners"].items():
                print(" ", status, ascii(owner))
        if args.wheel:
            print("Excluded wheel members:", report["excluded_members"])
        if args.commands:
            print("Command conflicts:", len(report["command_conflicts"]))
        print("Records:", report["records"], "External rows:", report["external_rows"],
              "Overlaps:", len(report["overlaps"]))
    findings = ("duplicate_projects", "changed_files", "record_gaps", "namespace_blockers",
                "import_shadows", "overlaps", "command_conflicts",
                "script_overlaps", "missing_scripts",
                "missing_files", "dropped_shared", "command_removal_risks", "script_conflicts")
    return int(any(report.get(key) for key in findings))


if __name__ == "__main__":
    sys.exit(main())
