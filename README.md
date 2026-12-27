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

## Results and limits

* Exit 0 means no overlapping in-scope claims. Exit 1 means overlap,
  even if every owner matches. Exit 2 means an inspection or usage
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
  in bin or Scripts are counted and skipped. Legacy egg metadata, files
  with no RECORD claims, and overlap between separate roots are outside
  scope. This checks ownership conflicts, not package authenticity or
  dependency compatibility.

Run `python -m unittest -v` from the extracted directory for the tests.
Tested on Windows with Python 3.9, 3.11, 3.12 and 3.14. MIT license.
