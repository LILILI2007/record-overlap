# Record Overlap

Find files claimed by more than one installed Python distribution and see
which recorded hashes match the bytes currently on disk. Run this before
removing a package, or when a dependency check passes but an import behaves
differently after an install.

Two distributions can install the same module. The second can replace
the first, and uninstalling either may remove the shared path. Even
identical copies can be affected. See [pip issue 4625](https://github.com/pypa/pip/issues/4625)
for an example of the underlying problem.

## Run

Download the source ZIP from Releases and extract it. Copy
`record_overlap.py` anywhere. Use a trusted Python 3.9+ interpreter.
No pip install or activation is required. Supply one site-packages
directory on the same machine as the environment.

```powershell
python -I -S record_overlap.py .venv\Lib\site-packages --json
```

```sh
python3 -I -S record_overlap.py .venv/lib/python3.12/site-packages
```

Adjust the path for your Python version. The tool reads installed
`.dist-info/RECORD` CSV files and hashes regular files with multiple
owners. It does not import the inspected packages, execute their entry
points, contact a package index or modify the installation. The flags
isolate the scanner from normal site startup and Python environment
variables.

For example, after installing two local wheels in order, you might see

```text
'common_demo/item.py'
  different 'claim_a-1.0.dist-info'
  match 'claim_b-1.0.dist-info'
```

The file matches the recorded SHA-256 from claim_b. This cannot prove
which installer wrote it. Check your dependency set and reproduce the
install in a fresh environment before removing either owner. Reinstall
the intended distribution in a clean environment if a file is lost.

## Preview a wheel install

Compare two or more local wheels, or check one or more wheels against
an existing installation containing at least one RECORD. For example,
substitute your own wheel filenames in either command.

```sh
python -I -S record_overlap.py --wheel a.whl --wheel b.whl --json
python -I -S record_overlap.py .venv/Lib/site-packages --wheel b.whl
```

Only destinations touched by incoming wheels are reported in this mode.
Each overlap lists the relative `path`, `incoming` wheel filenames,
`installed` RECORD owners and whether the file is `present` on disk
(`null` without an installation). An existing file with no owner also
counts. The `content` field compares incoming bytes and any existing
file. It reads `same` or `different`, or `missing` for a single incoming
file with an absent but claimed destination. Identical files still share
an uninstall risk. Upgrading a package can cause expected overlaps.

Use trusted wheels with distinct filenames. The preview reads ZIP members
without extracting them and assumes wheel roots and both
[purelib and platlib](https://packaging.python.org/en/latest/specifications/binary-distribution-format/)
share one site directory. It counts skipped scripts, headers and data
scheme files in `excluded_members`. It does not model generated files
such as launchers and bytecode, installer rewrites, dependency resolution
or removal of old versions. It does not validate the entire archive.

## Preview a package split or upgrade

An upgrade can remove a file that a new dependency just installed.
See [pip issue 8509](https://github.com/pypa/pip/issues/8509). Pass the
existing site directory and all the wheels in the planned change,
including new dependencies. For example, if split_demo 1.0 is installed
and version 2.0 moves a module to split_base, run

```sh
python -I -S record_overlap.py .venv/Lib/site-packages --upgrade --wheel split_demo-2.0-py3-none-any.whl --wheel split_base-1.0-py3-none-any.whl --json
```

The preview assumes each incoming project replaces any installed version
with the same normalized name from its versioned `.dist-info` directory.
Case and runs of dots, hyphens or underscores are normalized. Supply at
most one version per project on each side. The tool does not resolve
dependencies, compare version numbers or change the installation.

- `replaced` lists installed metadata directories selected for replacement.
  A single incoming owner replacing only itself is omitted from overlaps.
  With `--commands`, outgoing declarations are excluded.
- `transferred_from` on each overlap lists outgoing owners that stop
  shipping that path while a different wheel supplies it. If the new
  owner installs first, uninstalling the old one may delete its file.
- `dropped_shared` lists paths omitted by all incoming wheels where an
  outgoing and a remaining distribution share a claim. These also cause
  exit 1. A claim does not imply the file still exists.

These checks cannot predict installer order. The file comparison excludes
generated launchers and external paths. Compare against a clean
install and run `--missing` after upgrading a disposable environment.
In a local two-wheel split experiment on Windows, all four pip versions
listed below reported no broken requirements with `pip check` even though
the transferred module was missing.

## Find modules hidden by packages

Two wheels can install distinct files and still compete for an import.
For example, [roman 5.3.post0](https://github.com/zopefoundation/roman/issues/39)
ships `tests.py` and [textfsm 2.1.1](https://github.com/google/textfsm/issues/155)
ships `tests/__init__.py`. With both present under one directory, the
standard CPython finder selects the package for `import tests`.

```sh
python -I -S record_overlap.py --import-shadows --json --wheel roman-5.3.post0-py3-none-any.whl --wheel textfsm-2.1.1-py2.py3-none-any.whl
python -I -S record_overlap.py --import-shadows path/to/site-packages
```

Each entry in `import_shadows` gives the dotted `name`, relative
`module` and `package` paths, and the respective `module_owners` and
`package_owners`. A finding requires at least two provider labels and
causes exit 1. Combined previews include existing conflicts, excluding
claims removed by `--upgrade`.

This compares declarations without importing code. Missing files may
still have claims. Names must match exactly after host path grouping,
including nested identifier components. This check covers source files
and regular packages only. Namespace portions, native modules, stubs,
other import roots and custom loaders can change runtime behavior.

## Protect an implicit namespace

If your project imports `tests.local_case` from a local `tests/`
directory without an initializer, a dependency shipping `tests.py` or
`tests/__init__.py` can hide that directory even when the project
comes first on the search path. See [PEP 420](https://peps.python.org/pep-0420/).

```sh
python -I -S record_overlap.py --expect-namespace tests --wheel textfsm-2.1.1-py2.py3-none-any.whl
python -I -S record_overlap.py path/to/site-packages --expect-namespace tests --expect-namespace acme.plugins --json
```

The first command exits 1 and reports `tests/__init__.py`. The same
check on the 2.1.0 wheel exits 0. A single wheel suffices for this
check. You can also combine it with an upgrade preview.

Use a dotted name only when **every component** should remain an
implicit namespace. For `acme.plugins`, both `acme` and `acme.plugins`
are checked. JSON lists `namespace_blockers` with the requested
`namespace`, conflicting `path` and `owners`. Any blocker causes exit 1.
The same source claim limits apply as above. This does not require a
namespace directory to exist or inspect initializer code. Packages
that explicitly extend their search path are still reported.

## Check command names

Two packages with separate modules can still generate the same launcher.
Add `--commands` to either mode to compare
[console_scripts and gui_scripts](https://packaging.python.org/en/latest/specifications/entry-points/)
in UTF-8 `entry_points.txt` files, without importing the targets.

```sh
python -I -S record_overlap.py --wheel a.whl --wheel b.whl --commands
python -I -S record_overlap.py .venv/Lib/site-packages --commands --json
```

Exit 1 also covers duplicate command declarations, even if their targets
match. JSON adds `command_conflicts` with a normalized `command` and
`declarations` showing original name, group, source, target and whether
each is incoming. Windows groups names case-insensitively. With wheels,
only conflicts involving an incoming declaration are shown.

### Check whether an upgrade could remove a command

Add `--commands` to the upgrade preview when a CLI moves to a new
dependency. Even if the final installation declares the command only
once, uninstalling its previous owner can remove the new launcher.

```sh
python -I -S record_overlap.py .venv/Lib/site-packages --upgrade --commands --wheel split_demo-2.0-py3-none-any.whl --wheel split_base-1.0-py3-none-any.whl
```

With both flags, JSON adds `command_removal_risks`. Each entry shows
the normalized `command`, the `outgoing` declarations that lose that
name and the `active` declarations that would still need it. These can
belong to incoming wheels or packages staying installed. Each risk
causes exit 1. An ordinary replacement keeping its own command and a
retired command with no other owner do not trigger this check.

This compares declared names only. It cannot tell which executable is
active, account for installer-specific aliases or detect unrelated
programs on PATH. Consider separate environments for competing commands.

## Check script filenames before distributing a wheel

A wheel can ship a standalone script named `Tool` and a console entry
point named `tool`. Both need the same filename on a case-insensitive
POSIX volume. This can break later uninstalls or upgrades, as reported
in [pip issue 14550](https://github.com/pypa/pip/issues/14550).

```sh
python -I -S record_overlap.py --wheel example.whl --script-target posix-insensitive
python -I -S record_overlap.py --wheel a.whl --wheel b.whl --script-target windows --json
```

This separate mode accepts one or more wheels and checks only script
destinations. It works without a site directory. Choose the installation
target independently of the machine running the scanner.

| Target | Generated command filename | Comparison |
| --- | --- | --- |
| `posix` | command name | exact |
| `posix-insensitive` | command name | case folded |
| `windows` | command name plus `.exe` | case folded |

Raw files under `.data/scripts/` keep their relative names. Following
[pip 26.3 wrapper filtering](https://github.com/pypa/pip/blob/26.3/src/pip/_internal/operations/install/wheel.py),
the scanner skips a raw script when its basename matches a declared
entry point in the same wheel after stripping an optional `.exe`,
`-script.py` or `.pya` suffix. The suffix check ignores case but the
entry point comparison is exact.

Exit 1 indicates a collision. JSON reports `script_target`, `script_files`
(provider count after filtering), `skipped_wrappers` and `script_conflicts`
with each destination and its providers. Use `--commands` separately for
the declaration-only comparison. This filename model does not emulate
filesystem Unicode normalization, PATH lookup, special pip launcher
aliases, or installer-specific renaming. Windows installations were
tested locally. POSIX cases were tested with archive fixtures only.

## Identify a shared or missing launcher

For an installed environment, pass its trusted scripts directory explicitly.
For example, if a command changed after an install or disappeared after an
uninstall, run one of these commands.

```sh
python -I -S record_overlap.py .venv/Lib/site-packages --scripts-dir .venv/Scripts --commands
python3 -I -S record_overlap.py .venv/lib/python3.12/site-packages --scripts-dir .venv/bin --json
```

This matches [RECORD paths](https://packaging.python.org/en/latest/specifications/recording-installed-packages/)
against direct children of the resolved scripts directory, outside the site
root. A filename match in another directory does not count. The tool checks
existence for single claims and compares SHA-256 for competing claims.
It never runs the launchers or searches PATH. Use without `--wheel`.

JSON adds `script_overlaps` (script filenames with the same owner statuses
as shared modules) and `missing_scripts` (missing single claims with
`path` and `owner`). Either list being nonempty causes exit 1.
Missing shared scripts appear only in `script_overlaps`. A match identifies
the recorded bytes, not whether the command will work. If a script is
missing, check its remaining owner in a fresh environment.

## Diagnose files lost after an uninstall

```sh
python -I -S record_overlap.py .venv/Lib/site-packages --missing --scripts-dir .venv/Scripts
```

Once one distribution is removed, a shared module may disappear while
the remaining distribution still records it. Add `--missing` to an installed
scan to check single-owner site files for existence. JSON adds
`missing_files` entries with `path` and `owner`. These cause exit 1.
Missing shared paths remain in `overlaps`. This can take longer because
each path is checked. Single-owner `.pyc` and `.pyo` files are skipped
even for bytecode-only packages. A missing file alone cannot identify the
cause. Files absent from all remaining records cannot be detected.

## Find stale files in a reused install directory

A successful pip install with --target can leave an existing directory
untouched after a warning. All paths can exist while a module still
contains the previous build. Check a trusted, stable site directory with

~~~sh
python record_overlap.py ./target --verify-singles --json
~~~

This includes --missing and streams single-owner files with recorded
SHA-256 digests. JSON verified_files counts comparisons, including any
mismatches listed in changed_files. Missing paths appear in missing_files.
Either list triggers exit 1. Present files without a supported digest
count as unverified_files and do not fail this check. Single-owner .pyc
and .pyo files are excluded. Shared paths stay in overlaps. External
rows are outside this check. Large installations may take time to read.

A mismatch can reflect intentional edits. RECORD is local metadata and
cannot prove authenticity. Compare with a fresh installation in a separate
directory before deciding how to handle stale files.

## Check for multiple versions in a deployment folder

When reusing a target directory, a package upgrade can leave two
metadata directories even if the new version has completely different
files. In our offline tests with pip 24.0 and 26.1.2, installing 1.0
then 2.0 with pip install --target and --upgrade left both directories.
The output of pip list --path showed only 1.0. See
[pip issue 13763](https://github.com/pypa/pip/issues/13763) and
[issue 12890](https://github.com/pypa/pip/issues/12890).

~~~sh
python -I -S record_overlap.py build/vendor --duplicate-projects --json
~~~

Run before packaging. For example, a result with exit 1 might be

~~~json
{"distributions":2,"duplicate_projects":[
  {"project":"demo-lib","owners":["demo_lib-1.0.dist-info","demo_lib-2.0.dist-info"]}
]}
~~~

Rebuild into a fresh directory and check again. Do not guess which
metadata folder to remove. Both versions might claim shared files.

This standalone check reads only immediate directory names ending in
.dist-info. It splits at the last hyphen, lowercases the project and
collapses runs of dots, underscores and hyphens to a single hyphen.
It assumes standard versioned names and does not validate versions,
read RECORD or METADATA, import packages or predict import order.
Aliases of one version also count. Exit 0 means no duplicates in this
directory. Exit 2 covers input errors including no matching entries,
linked metadata directories and missing version separators.

## Inventory gaps before comparing owners

```sh
python -I -S record_overlap.py .venv/Lib/site-packages --record-gaps --json
```

Use this standalone mode when an installed scan stops at the first missing
RECORD. It checks every immediate .dist-info entry and lists one status per
flagged owner. An ordinary dependency check can pass even when ownership
records are missing. See [uv issue 16468](https://github.com/astral-sh/uv/issues/16468)
and [pip issue 12645](https://github.com/pypa/pip/issues/12645).

* missing, wrong-type, linked or unreadable describe the metadata path.
* empty or self-unlisted means no rows or no row naming RECORD itself.
* invalid-row, invalid-format or unsupported-path means a three-column CSV
  row, UTF-8 decoding, CSV parsing or local path interpretation failed.

Only --json can be combined with this option. Exit 0 means no gaps detected,
1 means review record_gaps, and 2 covers input errors including no .dist-info.
This checks basic structure and self-listing. It does not establish completeness,
read recorded payload files, check hashes or prove installation damage.
A system package manager may intentionally omit RECORD. Identify the original
installer and follow its guidance before making changes. See the
[installation recording specification](https://packaging.python.org/en/latest/specifications/recording-installed-packages/).


## Installed scan results and general limits

* Exit 0 means no findings in the selected checks. Exit 1 means a
  finding, including overlaps where every owner matches.
  Exit 2 means an inspection or usage
  error. Diagnostics can include local paths.
* JSON contains `records` (number of RECORD files), `external_rows`
  (rows outside the root) and `overlaps`. Each overlap has a relative
  `path` and an `owners` mapping keyed by the metadata directory name.
  `match` and `different` compare recorded SHA-256 to current content.
  `unknown` means no supported digest, as for many bytecode caches.
  `missing` means the shared path is absent.
* Use a stable, trusted installation. Missing RECORD files in dist-info,
  malformed CSV rows, duplicate claims within one record, and links or
  Windows reparse points along inspected paths can stop the scan.
  The supplied root itself is resolved first. Memory scales with the
  number of claims. Shared files are read in chunks.
* Paths are normalized lexically according to the host Python platform.
  Windows comparisons fold case. Filesystem aliases and hard links with
  different names are not grouped. Outside paths such as launcher scripts
  in bin or Scripts are counted in `external_rows` and skipped unless
  selected by `--scripts-dir`. Legacy egg metadata, files
  with no RECORD claims, and overlap between separate roots are outside
  scope. This checks ownership conflicts, not package authenticity or
  dependency compatibility.

## Verify locally

Run `python -m unittest -v` from the extracted directory. For an optional
offline integration test, run `python -I verify_install.py` with a Python
installation that includes venv and ensurepip. This creates a temporary
environment, builds tiny wheels, installs them with bundled pip and
runs their generated demo command. It checks the preview, recorded hashes
and detection of files lost after uninstalling the first wheel. It then
simulates an upgrade moving a command between two projects with no shared
module files. If the launcher disappears, the test checks the missing
claim, reinstalls its new owner locally and runs the restored command. The
temporary environment is removed on normal exit. Installers that reject
overwrites may fail this reproduction.

On Windows with Python 3.9, 3.11, 3.12 and 3.14 (bundled pip 22.0.4,
24.0, 26.3 and 26.1.2 respectively), both the module and launcher
disappeared after uninstall. The separate command also disappeared in
all four split upgrades despite a successful `pip check`. MIT license.
