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
