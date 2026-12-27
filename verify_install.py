"""Optional offline smoke tests with generated wheels and a disposable venv."""
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def build(folder, name, version="1.0", *, split=False):
    dist = f"{name}-{version}.dist-info/"
    command = "split-demo-cmd" if split else "record-overlap-demo"
    files = {
        name + ".py": f"def main(): print('{name}')\n",
        dist + "METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        dist + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    if not split:
        files["demo_shared/module.py"] = f"value = '{name}'\n"
        files["demo_shared/data.txt"] = "same"
    if split and version == "2.0":
        files[dist + "METADATA"] += "Requires-Dist: split-base==1.0\n"
    else:
        files[dist + "entry_points.txt"] = f"[console_scripts]\n{command} = {name}:main\n"
    wheel = folder / f"{name}-{version}-py3-none-any.whl"
    record = io.StringIO()
    writer = csv.writer(record)
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in files.items():
            data = text.encode()
            archive.writestr(path, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode()
            writer.writerow([path, "sha256=" + digest.rstrip("="), len(data)])
        writer.writerow([dist + "RECORD", "", ""])
        archive.writestr(dist + "RECORD", record.getvalue())
    return wheel


def require(ok, evidence):
    if not ok:
        raise RuntimeError(evidence)


def smoke(folder):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PIP_", "PYTHON"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    scanner = Path(__file__).resolve().with_name("record_overlap.py")

    def run(*args, expected=0):
        p = subprocess.run(args, cwd=folder, env=env, capture_output=True, timeout=120)
        require(p.returncode == expected, (args, p.returncode, p.stdout, p.stderr))
        return p.stdout.strip()

    def inspect(*args):
        return json.loads(run(sys.executable, "-I", "-S", scanner, "--commands",
                              "--json", *args, expected=1))

    a, b = [build(folder, name) for name in ("demo_a", "demo_b")]
    preview = inspect("--wheel", a, "--wheel", b)
    require({r["path"]: r["content"] for r in preview["overlaps"]} ==
            {"demo_shared/data.txt": "same", "demo_shared/module.py": "different"}, preview)
    require([c["command"] for c in preview["command_conflicts"]] == ["record-overlap-demo"],
            preview)
    root = folder / "env"
    run(sys.executable, "-I", "-m", "venv", root)
    windows = os.name == "nt"
    scripts = root / ("Scripts" if windows else "bin")
    python = scripts / ("python.exe" if windows else "python")
    launcher = scripts / ("record-overlap-demo.exe" if windows else "record-overlap-demo")
    site = Path(json.loads(run(python, "-I", "-c",
                               "import json,sysconfig; print(json.dumps(sysconfig.get_path('purelib')))")))
    require(site.resolve().is_relative_to(root.resolve()), site)
    pip = [python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
           "--no-cache-dir", "--no-input"]
    print("Bundled pip", run(*pip, "--version").split()[1].decode(), flush=True)
    for wheel, owner in ((a, b"demo_a"), (b, b"demo_b")):
        run(*pip, "install", "--no-index", "--no-deps", wheel)
        require(run(launcher) == owner, wheel.name)
    module = site / "demo_shared/module.py"
    require(module.read_bytes() == b"value = 'demo_b'\n", module)
    report = inspect(site, "--scripts-dir", scripts)
    expected = {"demo_a-1.0.dist-info": "different", "demo_b-1.0.dist-info": "match"}
    for group, path in (("overlaps", "demo_shared/module.py"), ("script_overlaps", launcher.name)):
        require([r["owners"] for r in report[group] if r["path"] == path] == [expected], report)
    run(*pip, "uninstall", "-y", "demo_a")
    print("After uninstall: module present", module.exists(), "launcher present", launcher.exists())
    if not launcher.exists() or not module.exists():
        after = inspect(site, "--scripts-dir", scripts, "--missing")
    if not launcher.exists():
        require(dict(path=launcher.name, owner="demo_b-1.0.dist-info") in after["missing_scripts"],
                after)
    if not module.exists():
        require(dict(path="demo_shared/module.py", owner="demo_b-1.0.dist-info")
                in after["missing_files"], after)
    # The projects share a command but no module paths. Remove the earlier
    # fixture first so its missing launcher cannot affect this check.
    run(*pip, "uninstall", "-y", "demo_b")
    old = build(folder, "split_demo", split=True)
    new = build(folder, "split_demo", "2.0", split=True)
    base = build(folder, "split_base", split=True)
    install = [*pip, "install", "--no-index", "--find-links", folder]
    run(*install, old)
    command = scripts / ("split-demo-cmd.exe" if windows else "split-demo-cmd")
    require(run(command) == b"split_demo", old.name)
    preview = inspect(site, "--upgrade", "--wheel", new, "--wheel", base)
    require(not preview["overlaps"] and not preview["command_conflicts"], preview)
    require([r["command"] for r in preview["command_removal_risks"]] == ["split-demo-cmd"],
            preview)
    run(*install, new)
    run(*pip, "check")
    print("After split upgrade: launcher present", command.exists())
    if not command.exists():
        after = inspect(site, "--scripts-dir", scripts)
        require(dict(path=command.name, owner="split_base-1.0.dist-info")
                in after["missing_scripts"], after)
        run(*install, "--force-reinstall", "--no-deps", base)
    require(run(command) == b"split_base", base.name)
    print("OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(tmp).resolve())
