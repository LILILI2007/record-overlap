import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import record_overlap as ro


def digest(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


class RecordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "site packages"
        self.root.mkdir()

    def record(self, name, *rows):
        folder = self.root / (name + ".dist-info")
        folder.mkdir()
        with (folder / "RECORD").open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)

    def cli(self, expected, *args):
        p = subprocess.run([sys.executable, "-I", "-S", ro.__file__, self.root, *args],
                           capture_output=True)
        self.assertEqual(p.returncode, expected, p.stderr)
        if expected == 2:
            self.assertFalse(p.stdout)
            self.assertTrue(p.stderr)
        return p.stdout

    def test_duplicate_metadata_without_records(self):
        names = ["demo_lib-2.dist-info", "Demo.Lib-1.dist-info", "other-2.dist-info"]
        for name in names:
            (self.root / name).mkdir()
        data = json.loads(self.cli(1, "--duplicate-projects", "--json"))
        self.assertEqual(data, dict(distributions=3, duplicate_projects=[
            dict(project="demo-lib", owners=sorted(names[:2]))]))
        self.assertIn(b"demo-lib", self.cli(1, "--duplicate-projects"))

    def test_unique_projects(self):
        self.record("app-1", ["a", "", ""])
        self.record("app_utils-1", ["a", "", ""])
        self.assertEqual(json.loads(self.cli(0, "--duplicate-projects", "--json"))[
            "duplicate_projects"], [])

    def test_duplicates_bad_input(self):
        self.cli(2, "--duplicate-projects")
        self.record("invalid")
        self.cli(2, "--duplicate-projects")

    def test_duplicate_metadata_file(self):
        (self.root / "foo-1.dist-info").touch()
        self.cli(2, "--duplicate-projects")

    def test_duplicate_metadata_standalone(self):
        self.record("foo-1")
        for option in ["--record-gaps", "--verify-singles", "--commands", "--missing"]:
            self.cli(2, "--duplicate-projects", option)

    def test_changed_single(self):
        self.record("a", ["data", digest(b"old"), "3"], ["ok", digest(b"ok"), ""],
                    ["unhashed", "", ""], ["gone", "", ""], ["cache.pyc", digest(b""), ""])
        for name in ("data", "ok", "unhashed"):
            (self.root / name).write_bytes(b"new" if name == "data" else name.encode())
        result = json.loads(self.cli(1, "--verify-singles", "--json"))
        self.assertEqual(result["verified_files"], 2)
        self.assertEqual(result["unverified_files"], 1)
        self.assertEqual(result["changed_files"], [dict(path="data", owner="a.dist-info")])
        self.assertEqual(result["missing_files"], [dict(path="gone", owner="a.dist-info")])
        self.assertIn(b"changed", self.cli(1, "--verify-singles"))

    def test_unknown_single_and_preview(self):
        self.record("a", ["file", "sha512=other", ""])
        (self.root / "file").touch()
        self.cli(0, "--verify-singles", "--missing")
        self.cli(2, "--verify-singles", "--record-gaps")
        self.cli(2, "--verify-singles", "--wheel", "test.whl")

    def test_shared_hash_only_in_overlaps(self):
        for owner in ("a", "b"):
            self.record(owner, ["shared", digest(b"old"), ""])
        (self.root / "shared").touch()
        result = json.loads(self.cli(1, "--verify-singles", "--json"))
        self.assertEqual(result["verified_files"], 0)
        self.assertEqual(result["changed_files"], [])
        self.assertEqual(len(result["overlaps"]), 1)

    def test_record_gaps(self):
        self.record("a", ["a.py", "", ""])
        self.record("b")
        self.record("c", ["c.dist-info/RECORD", "", ""])
        (self.root / "d.dist-info").mkdir()
        report = json.loads(self.cli(1, "--record-gaps", "--json"))
        self.assertEqual(report["distributions"], 4)
        self.assertEqual([r["status"] for r in report["record_gaps"]],
                         ["self-unlisted", "empty", "missing"])

    def test_record_bad_rows(self):
        self.record("a", ["bad"])
        self.record("b")
        (self.root / "b.dist-info/RECORD").write_bytes(bytes([255]))
        self.record("c", ["", "", ""])
        data = self.cli(1, "--record-gaps")
        self.assertIn(b"invalid-format", data)
        self.assertEqual(data.count(b"invalid-row"), 2)

    def test_record_type(self):
        (self.root / "a.dist-info/RECORD").mkdir(parents=True)
        self.assertIn(b"wrong-type", self.cli(1, "--record-gaps"))

    def test_record_absolute(self):
        self.record("a", [str(self.root / "a.dist-info/RECORD"), "", ""])
        self.cli(0, "--record-gaps")

    def test_record_usage(self):
        self.cli(2, "--record-gaps")
        self.record("a")
        self.cli(2, "--record-gaps", "--missing")

    def wheel(self, name, files):
        path = self.root.parent / (name + ".whl")
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr(name + "-1.dist-info/WHEEL", b"Wheel-Version: 1.0\n")
            for key, value in files.items():
                z.writestr(key, value)
        return str(path)

    def test_namespace_nested(self):
        self.record("a-1", ["org/__init__.py", "", ""], ["org/plugins.py", "", ""])
        self.cli(0)
        args = ["--expect-namespace", "org.plugins"] * 2
        rows = json.loads(self.cli(1, *args, "--json"))["namespace_blockers"]
        self.assertEqual(rows, [dict(namespace="org.plugins", path=path, owners=["a-1.dist-info"])
                                for path in ("org/__init__.py", "org/plugins.py")])
        self.assertIn(b"org/plugins.py", self.cli(1, *args))

    def test_namespace_portions(self):
        self.record("a-1", ["org/plugin/__init__.py", "", ""], ["tests/__init__.pyi", "", ""])
        self.record("b-1", ["org/module.py", "", ""])
        self.cli(0, "--expect-namespace", "org", "--expect-namespace", "tests")

    def test_namespace_arguments(self):
        for name in ("", ".bad", "foo..bar", "path/to", "a-b"):
            self.cli(2, "--expect-namespace", name)

    def test_namespace_upgrade(self):
        self.record("a-1", ["tests.py", "", ""])
        wheel = self.wheel("a", {"lib.py": b""})
        args = ["--expect-namespace", "tests", "--wheel", wheel]
        self.cli(1, *args)
        self.cli(0, *args, "--upgrade")

    def test_namespace_single_wheel(self):
        wheel = self.wheel("a", {"a-1.data/platlib/tests/__init__.py": b""})
        args = [sys.executable, "-I", "-S", ro.__file__, "--expect-namespace", "tests"]
        for extra, rc in (([], 2), (["--wheel", wheel], 1),
                          (["--wheel", wheel, "--script-target", "windows"], 2)):
            result = subprocess.run(args + extra, capture_output=True)
            self.assertEqual(result.returncode, rc, result.stderr)

    def test_import_shadows(self):
        self.record("a-1", ["tests.py", "", ""])
        self.record("b-1", ["tests/__init__.py", "", ""])
        self.cli(0)
        row, = json.loads(self.cli(1, "--import-shadows", "--json"))["import_shadows"]
        self.assertEqual(row, dict(name="tests", module="tests.py", package="tests/__init__.py",
                                   module_owners=["a-1.dist-info"], package_owners=["b-1.dist-info"]))
        self.assertIn(b"shadows", self.cli(1, "--import-shadows"))

    def test_import_preview(self):
        self.record("a-1", ["ns/demo.py", "", ""])
        wheel = self.wheel("b", {"b-1.data/purelib/ns/demo/__init__.py": b""})
        row, = json.loads(self.cli(1, "--import-shadows", "--wheel", wheel, "--json"))["import_shadows"]
        self.assertEqual(row["name"], "ns.demo")
        self.assertEqual(row["package_owners"], ["b.whl"])

    def test_import_upgrade_replaces(self):
        self.record("a-1", ["demo.py", "", ""])
        wheel = self.wheel("a", {"demo/__init__.py": b""})
        self.cli(1, "--import-shadows", "--wheel", wheel)
        self.cli(0, "--import-shadows", "--wheel", wheel, "--upgrade")

    def test_import_non_matches(self):
        self.record("a-1", ["ns/demo.py", "", ""], ["same.py", "", ""],
                    ["same/__init__.py", "", ""], ["data-dir/x.py", "", ""])
        self.record("b-1", ["ns/demo/helper.py", "", ""], ["ns/demo/__init__.pyi", "", ""],
                    ["data-dir/x/__init__.py", "", ""])
        self.cli(0, "--import-shadows")

    def test_import_multiple_wheels(self):
        a = self.wheel("a", {"sample.py": b""})
        b = self.wheel("b", {"sample/__init__.py": b""})
        report = ro.preflight(None, [a, b], shadows=True)
        self.assertEqual(report["overlaps"], [])
        self.assertEqual(report["import_shadows"][0]["name"], "sample")

    def test_upgrade_transfer(self):
        self.record("Split.Demo-0", ["common/model.py", "", ""], ["same.py", "", ""])
        new = self.wheel("split_demo", {"same.py": b"x"})
        base = self.wheel("base", {"common/model.py": b"y"})
        args = ["--wheel", new, "--wheel", base]
        original = json.loads(self.cli(1, "--json", *args))
        self.assertEqual(len(original["overlaps"]), 2)
        self.assertNotIn("replaced", original)
        report = json.loads(self.cli(1, "--upgrade", "--json", *args))
        self.assertEqual(report["replaced"], ["Split.Demo-0.dist-info"])
        row, = report["overlaps"]
        self.assertEqual(row["path"], "common/model.py")
        self.assertEqual(row["transferred_from"], report["replaced"])
        self.assertIn(b"Ownership transfer", self.cli(1, "--upgrade", *args))

    def test_upgrade_keeps_other_claims(self):
        self.record("old-0", ["keep", "", ""], ["drop", "", ""])
        self.record("peer-1", ["keep", "", ""], ["drop", "", ""])
        new = self.wheel("old", {"keep": b"x"})
        result = ro.preflight(self.root, [new], upgrade=True)
        self.assertEqual(result["dropped_shared"], [dict(path="drop",
            removed=["old-0.dist-info"], remaining=["peer-1.dist-info"])])
        self.assertEqual(result["overlaps"][0]["transferred_from"], [])
        self.assertEqual(result["overlaps"][0]["path"], "keep")

    def test_upgrade_dropped_only(self):
        for name in ("a-0", "b-0"):
            self.record(name, ["shared", "", ""])
        a, b = self.wheel("a", {}), self.wheel("b", {})
        self.assertIn(b"Dropped shared path", self.cli(1, "--upgrade", "--wheel", a))
        self.cli(0, "--upgrade", "--wheel", a, "--wheel", b)

    def test_upgrade_command(self):
        self.record("a-0", ["a.py", "", ""])
        text = "[console_scripts]\ntool = a:main\n"
        (self.root / "a-0.dist-info/entry_points.txt").write_text(text, encoding="utf8")
        wheel = self.wheel("a", {"a.py": b"", "a-1.dist-info/entry_points.txt": text})
        self.cli(0, "--upgrade", "--commands", "--wheel", wheel)

    def test_move_command_between_projects(self):
        self.record("a-0", ["a.py", "", ""])
        (self.root / "a-0.dist-info/entry_points.txt").write_text(
            "[console_scripts]\ntool = a:main\n", encoding="utf8")
        a = self.wheel("a", {"a.py": b""})
        b = self.wheel("b", {"b-1.dist-info/entry_points.txt": "[gui_scripts]\ntool = b:run\n"})
        args = ["--upgrade", "--wheel", a, "--wheel", b]
        self.cli(0, *args)
        self.cli(0, "--upgrade", "--commands", "--wheel", a)
        result = json.loads(self.cli(1, "--json", "--commands", *args))
        self.assertEqual(result["command_conflicts"], [])
        self.assertEqual(result["overlaps"], [])
        risk, = result["command_removal_risks"]
        self.assertEqual(risk["outgoing"][0]["source"], "a-0.dist-info")
        self.assertEqual(risk["active"][0]["target"], "b:run")
        self.assertIn(b"Command removal risk", self.cli(1, "--commands", *args))

    def test_command_still_claimed_after_upgrade(self):
        for name in ("a", "b"):
            self.record(name + "-0", [name + ".py", "", ""])
            (self.root / (name + "-0.dist-info") / "entry_points.txt").write_text(
                "[console_scripts]\ntool = demo:main\n", encoding="utf8")
        a = self.wheel("a", {})
        result = json.loads(self.cli(1, "--json", "--upgrade", "--commands", "--wheel", a))
        risk, = result["command_removal_risks"]
        self.assertEqual(risk["active"][0]["source"], "b-0.dist-info")
        self.assertFalse(risk["active"][0]["incoming"])

    def test_command_transfer_case(self):
        self.record("a-0", ["a.py", "", ""])
        (self.root / "a-0.dist-info/entry_points.txt").write_text(
            "[console_scripts]\nTool = a:main\n", encoding="utf8")
        a = self.wheel("a", {})
        b = self.wheel("b", {"b-1.dist-info/entry_points.txt": "[console_scripts]\ntool = b:run\n"})
        self.cli(int(os.name == "nt"), "--upgrade", "--commands", "--wheel", a, "--wheel", b)

    def test_upgrade_requires_unique_projects(self):
        self.record("a-0", ["a.py", "", ""])
        a = self.wheel("a", {})
        self.cli(2, "--upgrade")
        self.cli(2, "--upgrade", "--wheel", self.wheel("b.c", {}),
                 "--wheel", self.wheel("b_c", {}))
        self.record("a-2", ["b.py", "", ""])
        self.cli(2, "--upgrade", "--wheel", a)

    def scripts(self, expected, target, *wheels):
        args = [sys.executable, "-I", "-S", ro.__file__, "--json", "--script-target", target]
        for wheel in wheels:
            args.extend(["--wheel", wheel])
        proc = subprocess.run(args, capture_output=True)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        if expected != 2:
            return json.loads(proc.stdout)

    def test_script_raw_and_generated(self):
        wheel = self.wheel("a", {"a-1.data/scripts/Tool": b"raw",
            "a-1.dist-info/entry_points.txt": "[console_scripts]\ntool = a:main\n"})
        self.scripts(0, "posix", wheel)
        self.scripts(0, "windows", wheel)
        report = self.scripts(1, "posix-insensitive", wheel)
        conflict, = report["script_conflicts"]
        self.assertEqual(conflict["destination"], "tool")
        self.assertEqual({p["path"] for p in conflict["providers"]}, {"Tool", "tool"})

    def test_wrapper_filter_is_local(self):
        files = {"a-1.data/scripts/tool" + suffix: b"raw"
                 for suffix in ("", ".EXE", "-script.py", ".pya")}
        files["a-1.dist-info/entry_points.txt"] = "[gui_scripts]\ntool = a:main\n"
        a = self.wheel("a", files)
        b = self.wheel("b", {"b-1.data/scripts/tool.exe": b"raw"})
        result = self.scripts(1, "windows", a, b)
        self.assertEqual(result["skipped_wrappers"], 4)
        self.assertEqual(result["script_files"], 2)
        self.assertEqual(result["script_conflicts"][0]["destination"], "tool.exe")
        self.scripts(0, "posix", a, b)

    def test_two_generated_scripts(self):
        a = self.wheel("a", {"a-1.dist-info/entry_points.txt":
            "[console_scripts]\nTool = a:main\ntool = a:other\n"})
        self.scripts(0, "posix", a)
        self.scripts(1, "windows", a)
        self.scripts(1, "posix-insensitive", a)

    def test_raw_script_paths(self):
        a = self.wheel("a", {"a-1.data/scripts/sub/tool": b"x", "a-1.data/scripts/tool": b"y"})
        b = self.wheel("b", {"b-1.data/scripts/sub/tool": b"z"})
        self.scripts(0, "windows", a)
        result = self.scripts(1, "posix", a, b)
        self.assertEqual(result["script_conflicts"][0]["destination"], "sub/tool")

    def test_bad_script_inputs(self):
        a = self.wheel("a", {"a-1.data/scripts/../bad": b""})
        self.scripts(2, "windows", a)
        self.scripts(2, "posix")
        self.cli(2, "--script-target", "windows", "--wheel", a)

    def test_pair(self):
        a = self.wheel("a", {"a-1.data/purelib/pkg/mod.py": b"a", "data": b"x"})
        b = self.wheel("b", {"b-1.data/platlib/pkg/mod.py": b"b", "data": b"x",
                             "b-1.data/scripts/absent": b"x"})
        p = subprocess.run([sys.executable, ro.__file__, "--json", "--wheel", a, "--wheel", b],
                           capture_output=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        report = json.loads(p.stdout)
        self.assertEqual(report["excluded_members"], 1)
        rows = report["overlaps"]
        self.assertEqual([(r["path"], r["content"]) for r in rows],
                         [("data", "same"), ("pkg/mod.py", "different")])
        self.assertIsNone(rows[0]["present"])

    def test_installed_and_unclaimed(self):
        self.record("a", ["lost", "", ""], ["owned", digest(b"old"), 3])
        (self.root / "owned").write_bytes(b"old")
        (self.root / "orphan").write_bytes(b"same")
        wheel = self.wheel("b", {"owned": b"new", "orphan": b"same", "lost": b"x"})
        rows = json.loads(self.cli(1, "--wheel", wheel, "--json"))["overlaps"]
        self.assertEqual([r["content"] for r in rows], ["missing", "same", "different"])
        self.assertEqual(rows[1]["installed"], [])
        self.assertTrue(rows[1]["present"])
        self.assertEqual(rows[2]["installed"], ["a.dist-info"])
        self.assertEqual((self.root / "owned").read_bytes(), b"old")
        self.assertFalse((self.root / "lost").exists())

    def points(self, name, text):
        self.record(name)
        (self.root / (name + ".dist-info") / "entry_points.txt").write_text(
            text, encoding="utf-8")

    def test_commands(self):
        self.points("a", "[console_scripts]\nrun = a:main\n")
        self.points("b", "[gui_scripts]\nrun=b:start\n")
        self.cli(0)
        report = json.loads(self.cli(1, "--commands", "--json"))
        self.assertEqual(report["overlaps"], [])
        conflict, = report["command_conflicts"]
        self.assertEqual(conflict["command"], "run")
        self.assertEqual([d["target"] for d in conflict["declarations"]], ["a:main", "b:start"])
        self.assertIn(b"gui_scripts", self.cli(1, "--commands"))

    def test_commands_case(self):
        self.points("a", "[console_scripts]\nRUN = a:main\nrun = a:other\n")
        self.cli(1 if os.name == "nt" else 0, "--commands")

    def test_plugin_group(self):
        self.points("a", "[plugin]\nrun = a:main\n")
        self.points("b", "[console_scripts]\nrun = b:start\n")
        self.cli(0, "--commands")

    def test_command_preview(self):
        self.points("a", "[console_scripts]\nold = a:old\nrun = a:main\n")
        self.points("b", "[console_scripts]\nold = b:old\n")
        wheel = self.wheel("c", {"c-1.dist-info/entry_points.txt": b"[console_scripts]\nrun=c:go"})
        report = json.loads(self.cli(1, "--commands", "--wheel", wheel, "--json"))
        row, = report["command_conflicts"]
        self.assertEqual(row["command"], "run")
        self.assertEqual([d["incoming"] for d in row["declarations"]], [False, True])

    def test_commands_between_wheels(self):
        self.record("installed")
        args = []
        for label in "ab":
            args.extend(["--wheel", self.wheel(label, {
                label + "-1.dist-info/entry_points.txt": b"[console_scripts]\nx=m:main"})])
        self.cli(0, *args)
        self.cli(1, "--commands", *args)

    def test_invalid_command_metadata(self):
        self.points("a", "broken")
        self.cli(0)
        self.cli(2, "--commands")

    def test_installed_file_blocks_directory(self):
        self.record("a", ["pkg", "", ""])
        (self.root / "pkg").write_bytes(b"x")
        self.cli(2, "--wheel", self.wheel("b", {"pkg/b.py": b""}))

    def test_no_overlap(self):
        self.record("a", ["pkg/a.py", "", ""])
        self.cli(0, "--wheel", self.wheel("b", {"pkg/b.py": b""}))

    def test_malformed_wheel(self):
        self.record("a", ["x", "", ""])
        for files in ({"../x": b""}, {"x": b"", "b-1.data/purelib/x": b""},
                      {"dir": b"", "dir/x": b""}, {"b-1.data/bogus/x": b""}):
            self.cli(2, "--wheel", self.wheel("b", files))

    def test_duplicate_wheel(self):
        self.record("a", ["x", "", ""])
        wheel = self.wheel("b", {})
        self.cli(2, "--wheel", wheel, "--wheel", wheel)

    def test_overlap(self):
        name = "comma, 中文.py"
        content = b"raise RuntimeError('do not import')\n"
        (self.root / name).write_bytes(content)
        self.record("a", [name, digest(b"old"), 3])
        self.record("b", ["./" + name, digest(content), len(content)])
        report = json.loads(self.cli(1, "--json"))
        self.assertEqual(report["overlaps"], [
            dict(path=name, owners={"a.dist-info": "different", "b.dist-info": "match"})])
        self.assertNotIn("RuntimeError", str(report))
        self.assertEqual((self.root / name).read_bytes(), content)

    def test_identical_still_at_risk(self):
        data = b"x" * 300000
        (self.root / "shared").write_bytes(data)
        for name in "ab":
            self.record(name, ["shared", digest(data), len(data)])
        self.assertEqual(self.cli(1).count(b"match"), 2)

    def test_unknown(self):
        (self.root / "shared").write_bytes(b"x")
        self.record("a", ["shared", "", ""])
        self.record("b", ["shared", "sha512=other", 1])
        self.assertEqual(self.cli(1).count(b"unknown"), 2)

    def test_missing(self):
        for name in "ab":
            self.record(name, ["missing.py", "", ""])
        self.assertEqual(self.cli(1).count(b"missing "), 2)

    def test_outside(self):
        for name in "ab":
            self.record(name, ["../../bin/app", "", ""], [name, "", ""])
        self.assertEqual(json.loads(self.cli(0, "--json")),
                         dict(records=2, external_rows=2, overlaps=[]))

    def test_missing_site(self):
        self.record("a", ["pkg/mod.py", "", ""], ["data", "", ""], ["../bin/other", "", ""])
        (self.root / "data").write_bytes(b"ok")
        self.cli(0)
        report = json.loads(self.cli(1, "--missing", "--json"))
        self.assertEqual(report["missing_files"], [dict(path="pkg/mod.py", owner="a.dist-info")])
        self.assertIn(b"Missing file", self.cli(1, "--missing"))
        self.cli(2, "--missing", "--wheel", self.wheel("b", {}))

    def test_skip_optional_cache(self):
        self.record("a", ["__pycache__/m.pyc", "", ""], ["old.pyo", "", ""])
        self.cli(0, "--missing")

    def test_missing_shared_once(self):
        for name in "ab":
            self.record(name, ["lost", "", ""])
        report = json.loads(self.cli(1, "--missing", "--json"))
        self.assertEqual(report["missing_files"], [])
        self.assertEqual(len(report["overlaps"]), 1)

    def test_scripts(self):
        scripts = self.root.parent / "bin"
        scripts.mkdir()
        exe = scripts / "run"
        exe.write_bytes(b"active")
        self.record("a", ["../bin/run", digest(b"old"), 3])
        self.record("b", [str(exe), digest(b"active"), 6])
        self.cli(0)
        report = json.loads(self.cli(1, "--scripts-dir", scripts, "--json"))
        self.assertEqual(report["external_rows"], 2)
        self.assertEqual(report["script_overlaps"], [
            dict(path="run", owners={"a.dist-info": "different", "b.dist-info": "match"})])
        self.assertEqual(exe.read_bytes(), b"active")

    def test_missing_single_script(self):
        scripts = self.root.parent / "bin"
        scripts.mkdir()
        self.record("a", ["../bin/missing", "", ""], ["../bin/ok", "", ""])
        (scripts / "ok").touch()
        report = json.loads(self.cli(1, "--scripts-dir", scripts, "--json"))
        self.assertEqual(report["missing_scripts"], [dict(path="missing", owner="a.dist-info")])
        self.assertEqual(report["script_overlaps"], [])

    def test_missing_shared_script(self):
        scripts = self.root.parent / "bin"
        scripts.mkdir()
        for name in "ab":
            self.record(name, ["../bin/missing", "", ""])
        out = self.cli(1, "--scripts-dir", scripts)
        self.assertEqual(out.count(b"missing "), 2)

    def test_scripts_scope(self):
        scripts = self.root.parent / "bin"
        scripts.mkdir()
        for name in "ab":
            self.record(name, ["../other/run", "", ""], ["../bin/sub/run", "", ""])
        self.cli(0, "--scripts-dir", scripts)
        self.cli(2, "--scripts-dir", self.root)
        self.cli(2, "--scripts-dir", scripts, "--wheel", self.wheel("c", {}))

    def test_script_directory(self):
        scripts = self.root.parent / "bin"
        (scripts / "run").mkdir(parents=True)
        self.record("a", ["../bin/run", "", ""])
        self.cli(2, "--scripts-dir", scripts)

    def test_absolute_inside(self):
        self.record("a", [str(self.root / "x"), "", ""])
        self.record("b", ["x", "", ""])
        self.cli(1)

    def test_case(self):
        self.record("a", ["File", "", ""])
        self.record("b", ["file", "", ""])
        self.cli(1 if os.name == "nt" else 0)

    def test_duplicate(self):
        self.record("a", ["x", "", ""], ["./x", "", ""])
        self.cli(2, "--json")

    def test_bad_row(self):
        self.record("a", ["x", ""])
        self.cli(2)

    def test_bad_digest(self):
        self.record("a", ["x", "sha256=bad", ""])
        self.cli(2)

    def test_incomplete(self):
        self.cli(2)
        (self.root / "a.dist-info").mkdir()
        self.cli(2)

    def test_nonregular(self):
        (self.root / "folder").mkdir()
        for name in "ab":
            self.record(name, ["folder", "", ""])
        self.cli(2)

    def test_indirect(self):
        target = self.root.parent / "other"
        target.mkdir()
        link = self.root / "folder"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                           capture_output=True, check=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        for name in "ab":
            self.record(name, ["folder/x", "", ""])
        self.cli(2)


if __name__ == "__main__":
    unittest.main()
