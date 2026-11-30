"""The Pages artifact keeps every retained path, dot-paths included (BG-2 run 46523779557)."""
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts import bg2_pages_artifact as artifact
from scripts.bg2_publication_gate import digest, read_archive

ROOT = Path(__file__).resolve().parents[1]
# The failing path from the run, plus its twin, the host control file and other hidden segments.
FILES = {
    "index.html": b"<!doctype html><title>BG-2</title>",
    ".nojekyll": b"",
    "beta/legal/original/research/originals/scipy-sdist/subprojects/cobyqa/.github/workflows/license.yml": b"name: license\n",
    "beta/third_party/compiled_notice_evidence/originals/scipy-sdist/subprojects/cobyqa/.github/workflows/license.yml": b"name: license\n",
    "beta/third_party/.well-known/notice.txt": b"notice",
    "beta/third_party/pkg/.gitignore": b"*.pyc\n",
    "assets/data.json": b'{"fixture":true}',
}
FILES_KEY_DOT = next(n for n in FILES if "/.github/" in n)


def make_zip(path: Path, files: dict) -> Path:
    with ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def extract(archive: Path, root: Path) -> Path:
    for name, data in read_archive(archive).items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def setup(tmp_path, files=FILES):
    archive = make_zip(tmp_path / "site.zip", files)
    return archive, extract(archive, tmp_path / "pages"), digest(archive.read_bytes())


def test_every_retained_path_including_dot_paths_is_in_the_pages_tar(tmp_path):
    archive, root, pin = setup(tmp_path)
    out = tmp_path / "artifact.tar"
    result = artifact.build(root, archive, pin, out)
    with tarfile.open(out) as tar:
        names = {m.name[2:] for m in tar.getmembers() if m.isfile()}
        data = {m.name[2:]: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    assert names == set(read_archive(archive)) == set(FILES)
    assert data == FILES
    assert result["files"] == len(FILES) and result["dotPathFiles"] == 5
    assert result["tarSha256"] == digest(out.read_bytes())


def test_tar_is_deterministic(tmp_path):
    archive, root, pin = setup(tmp_path)
    artifact.build(root, archive, pin, tmp_path / "a.tar")
    artifact.build(root, archive, pin, tmp_path / "b.tar")
    assert (tmp_path / "a.tar").read_bytes() == (tmp_path / "b.tar").read_bytes()


@pytest.mark.skipif(shutil.which("tar") is None, reason="GNU tar not available")
def test_the_upload_pages_artifact_excludes_would_drop_these_files(tmp_path):
    # The exact flags actions/upload-pages-artifact@v4 uses (job log lines 301-307): the regression this fixes.
    _, root, _ = setup(tmp_path)
    out = tmp_path / "upstream.tar"
    subprocess.run(["tar", "--dereference", "--hard-dereference", "--directory", str(root), "-cf", str(out),
                    "--exclude=.git", "--exclude=.github", "--exclude=.[^/]*", "."], check=True)
    with tarfile.open(out) as tar:
        kept = {m.name[2:] for m in tar.getmembers() if m.isfile()}
    assert kept == {"index.html", "assets/data.json"}, kept


def test_pin_tree_and_tar_mismatches_hold_before_upload(tmp_path):
    archive, root, pin = setup(tmp_path)
    with pytest.raises(RuntimeError, match="hash mismatch"):
        artifact.build(root, archive, "0" * 64, tmp_path / "x.tar")
    assert not (tmp_path / "x.tar").exists()
    (root / FILES_KEY_DOT).unlink()
    with pytest.raises(RuntimeError, match=r"Pages tree differs .*missing 1.*\.github"):
        artifact.build(root, archive, pin, tmp_path / "y.tar")
    assert not (tmp_path / "y.tar").exists()



def test_changed_or_extra_tree_bytes_hold(tmp_path):
    archive, root, pin = setup(tmp_path)
    (root / "assets/data.json").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="changed 1"):
        artifact.build(root, archive, pin, tmp_path / "x.tar")
    (tmp_path / "second").mkdir()
    archive, root, pin = setup(tmp_path / "second")
    (root / "extra.txt").write_bytes(b"not approved")
    with pytest.raises(RuntimeError, match="extra 1"):
        artifact.build(root, archive, pin, tmp_path / "y.tar")


def test_a_tar_that_lost_a_dot_path_is_refused(tmp_path):
    archive, root, pin = setup(tmp_path)
    original = artifact.write_tar

    def dropping(files, output):
        original({n: b for n, b in files.items() if "/.github/" not in n}, output)

    artifact.write_tar = dropping
    try:
        with pytest.raises(RuntimeError, match=r"Pages artifact tar differs .*missing 2"):
            artifact.build(root, archive, pin, tmp_path / "x.tar")
    finally:
        artifact.write_tar = original


@pytest.mark.skipif(os.name == "nt", reason="symlinks need POSIX")
def test_links_and_existing_output_are_refused(tmp_path):
    archive, root, pin = setup(tmp_path)
    (root / "link.html").symlink_to(root / "index.html")
    with pytest.raises(RuntimeError, match="link or special file"):
        artifact.build(root, archive, pin, tmp_path / "x.tar")
    (root / "link.html").unlink()
    (tmp_path / "exists.tar").write_bytes(b"")
    with pytest.raises(RuntimeError, match="must be new"):
        artifact.build(root, archive, pin, tmp_path / "exists.tar")


def test_delivery_workflow_uploads_our_tar_not_upload_pages_artifact():
    workflow = (ROOT / ".github/workflows/bg2-pages-delivery.yml").read_text()
    steps = [line.strip() for line in workflow.splitlines() if line.strip().startswith("uses:") or line.strip().startswith("- uses:")]
    assert not any("upload-pages-artifact" in s for s in steps), "the excluding upload action is gone"
    assert "python -m scripts.bg2_pages_artifact --root build/pages" in workflow
    assert "candidate/site.zip" in workflow and "candidate/previous-site.zip" in workflow
    assert "vars.BG2_CANDIDATE_SHA256" in workflow and "vars.BG2_PREVIOUS_SITE_SHA256" in workflow
    build = workflow.index("scripts.bg2_pages_artifact")
    upload = workflow.index("name: github-pages")
    deploy = workflow.index("uses: actions/deploy-pages@v4")
    verify = workflow.index("scripts.verify_bg2_served")
    assert build < upload < deploy < verify, "build, upload, deploy, then verify served bytes"
    assert "path: ${{ runner.temp }}/artifact.tar" in workflow
