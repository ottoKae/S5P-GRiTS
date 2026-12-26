"""Exercise checkout and source ZIP checks in disposable copies of the approved files."""

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREVIEWS = {
    "README.md": "assets/launch-sites-demo.en.png",
    "README.zh-CN.md": "assets/launch-sites-demo.png",
}


@pytest.fixture
def source(tmp_path):
    config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    paths = tomllib.loads(config)["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"]
    for name in paths:
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    return tmp_path


def test_static_demo_only(source):
    config = (source / "pyproject.toml").read_text(encoding="utf-8")
    command = [sys.executable, "tools/release_check.py", "--report", "audit.json", "--zip"]
    subprocess.run([*command, "ok.zip"], cwd=source, check=True)
    with ZipFile(source / "ok.zip") as archive:
        members = [name.removeprefix("S5P-GRiTS/") for name in archive.namelist()]
    assert {name for name in members if name.endswith(".png")} == set(PREVIEWS.values())
    for readme, image in PREVIEWS.items():
        assert f"]({image})" in (source / readme).read_text(encoding="utf-8")
    assert not any(name.startswith(("webapp/", "outputs/", "state/", "docs/assets/")) for name in members)

    # Even a mistaken edit to the package list must not approve extra files.
    extra = [
        "webapp/README.md", "data/source.md", "research/local.py", "assets/third.png",
        "grid.geojson", "demo.html", "RELEASE_PLAN.zh-CN.md",
    ]
    for name in extra:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    anchor = json.dumps(PREVIEWS["README.md"])
    expanded = ", ".join([anchor, *map(json.dumps, extra)])
    (source / "pyproject.toml").write_text(config.replace(anchor, expanded), encoding="utf-8")
    for image in PREVIEWS.values():
        (source / image).write_bytes(b"replacement")
    result = subprocess.run([*command, "blocked.zip"], cwd=source, check=False)
    assert result.returncode != 0 and not (source / "blocked.zip").exists()
    findings = json.loads((source / "audit.json").read_text(encoding="utf-8"))["findings"]
    assert {entry["file"] for entry in findings} == {*PREVIEWS.values(), *extra}


def test_git_file_list_before_packaging(source):
    command = [sys.executable, "tools/release_check.py", "--report", "audit.json"]
    strict = [*command, "--require-git"]
    assert subprocess.run(strict, cwd=source).returncode != 0
    report = source / "audit.json"
    assert not json.loads(report.read_text(encoding="utf-8"))["git_checked"]

    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    viewer = "local preview.html"
    research = "research/local.py"
    (source / "research").mkdir()
    for name in [
        viewer, research, "notes.htm", "download.partial", "temp.tmp", "local.db", "secrets.toml",
        "RELEASE_PLAN.zh-CN.md", "RELEASE_LOCAL.zh-CN.md", "PRIVATE_HANDOVER.zh-CN.md",
    ]:
        (source / name).write_bytes(b"fixture")
    subprocess.run(["git", "add", "--", "."], cwd=source, check=True)
    subprocess.run(strict, cwd=source, check=True)
    assert json.loads(report.read_text(encoding="utf-8"))["git_checked"]

    # A forced add bypasses .gitignore. A cached removal leaves the file on disk.
    subprocess.run(["git", "add", "-f", "--", viewer, research], cwd=source, check=True)
    subprocess.run(["git", "rm", "--cached", "--", "README.md"], cwd=source, check=True)
    result = subprocess.run([*command, "--zip", "blocked.zip"], cwd=source)
    assert result.returncode != 0 and not (source / "blocked.zip").exists()
    findings = json.loads(report.read_text(encoding="utf-8"))["findings"]
    assert {(item["file"], item["issue"]) for item in findings} == {
        (viewer, "tracked outside source list"),
        (research, "tracked outside source list"),
        ("README.md", "source path not tracked"),
    }
