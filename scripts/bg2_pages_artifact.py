"""Build the GitHub Pages artifact tar from verified bytes, keeping dot-paths.

actions/upload-pages-artifact@v4 runs tar with --exclude=.git --exclude=.github
--exclude=".[^/]*", so every path containing a dot-directory was dropped before
deployment, and the served-byte verifier then refused the release (BG-2 run
46523779557: ``.../cobyqa/.github/workflows/license.yml`` returned 404).

This module writes the tar itself, with nothing excluded, and proves before
upload that the tar holds exactly the retained archive's files and bytes:
1. the retained ZIP matches its protected SHA-256 pin;
2. the extracted tree equals the ZIP (same paths, same bytes, regular files only);
3. the written tar, read back, equals the ZIP (same paths, same bytes).
Any difference holds the release before anything is uploaded or deployed.
"""
from __future__ import annotations

import argparse
import io
import json
import tarfile
from pathlib import Path

from scripts.bg2_publication_gate import digest, hold, read_archive

MTIME = 0  # deterministic tar: fixed time, owner and modes


def tree_files(root: Path) -> dict[str, bytes]:
    if not root.is_dir() or root.is_symlink():
        hold("Pages tree is missing or not a directory")
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            hold("Pages tree contains a link or special file")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def _same(label: str, have: dict[str, bytes], want: dict[str, bytes]) -> None:
    missing = sorted(set(want) - set(have))
    extra = sorted(set(have) - set(want))
    changed = sorted(n for n in set(want) & set(have) if digest(have[n]) != digest(want[n]))
    if missing or extra or changed:
        first = (missing or extra or changed)[0]
        hold(f"{label} differs from the retained archive "
             f"(missing {len(missing)}, extra {len(extra)}, changed {len(changed)}; first {first!r})")


def write_tar(files: dict[str, bytes], output: Path) -> None:
    if output.exists():
        hold("Pages artifact output must be new")
    dirs = sorted({"/".join(n.split("/")[:i]) for n in files for i in range(1, n.count("/") + 1)})
    with tarfile.open(output, "w", format=tarfile.PAX_FORMAT) as tar:
        for name in dirs:
            info = tarfile.TarInfo("./" + name)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, MTIME
            tar.addfile(info)
        for name in sorted(files):
            info = tarfile.TarInfo("./" + name)
            info.size, info.mode, info.mtime = len(files[name]), 0o644, MTIME
            tar.addfile(info, io.BytesIO(files[name]))


def read_tar(path: Path) -> dict[str, bytes]:
    files = {}
    with tarfile.open(path, "r:") as tar:
        for member in tar.getmembers():
            name = member.name[2:] if member.name.startswith("./") else member.name
            if member.isdir():
                continue
            if not member.isfile() or not name or name.startswith("/") or ".." in name.split("/") or name in files:
                hold("Pages artifact contains an unsafe or duplicate entry")
            files[name] = tar.extractfile(member).read()
    return files


def build(root: Path, archive: Path, expected_sha256: str, output: Path) -> dict:
    if digest(archive.read_bytes()) != expected_sha256:
        hold("retained archive hash mismatch")
    want = read_archive(archive)
    _same("Pages tree", tree_files(root), want)
    write_tar(want, output)
    _same("Pages artifact tar", read_tar(output), want)
    dot_paths = sorted(n for n in want if any(p.startswith(".") for p in n.split("/")))
    return {"files": len(want), "dotPathFiles": len(dot_paths), "tarSha256": digest(output.read_bytes()),
            "archiveSha256": expected_sha256}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--root", type=Path, required=True, help="verified Pages tree (build/pages)")
    p.add_argument("--zip", type=Path, required=True, help="retained archive the tree came from")
    p.add_argument("--sha256", required=True, help="protected SHA-256 pin of that archive")
    p.add_argument("--output", type=Path, required=True, help="artifact.tar to upload as github-pages")
    a = p.parse_args()
    print(json.dumps(build(a.root, a.zip, a.sha256, a.output), sort_keys=True))
