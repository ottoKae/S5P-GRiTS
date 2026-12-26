"""Audit the explicit source distribution list and optionally write a clean source ZIP.

No staging, committing, pushing or reading account credential stores.
This is a conservative pattern check, not a complete secret-scanner substitute.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO_SHA256 = {
    "assets/launch-sites-demo.png": "8f356eb210e8305fd250db0fa0e8bb40775ba1adf04da67f39af5f4842674ab9",
    "assets/launch-sites-demo.en.png": "197998f5914a94dbf8cf0405c049cc618de60644917a2b5a256961866c2a1434",
}
FORBIDDEN = {
    "outputs",
    "state",
    "node_modules",
    "dist",
    "build",
    ".git",
    "__pycache__",
    ".venv",
    "test-results",
    "playwright-report",
    ".aws",
    "webapp",
    "web",
    "data",
    "research",
    "snapshots",
    "private_handover.zh-cn.md",
    "release_local.zh-cn.md",
    "release_plan.zh-cn.md",
    "secrets.toml",
}
SIGNATURES = {
    "private-key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "google-access-key": re.compile(rb"AIza[0-9A-Za-z_-]{35}"),
    "github-token": re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
    "aws-access-key": re.compile(rb"(?:AKIA|ASIA)[A-Z0-9]{16}"),
    "personal-gee-project": re.compile(rb"\bgee-[a-z]?\d{6,}\b"),
    "workstation-path": re.compile(
        rb"(?:[A-Za-z]:[\\/]+(?:Users|Project)|/(?:home|Users)/)[\\/\w.-]+", re.IGNORECASE
    ),
    "service-account": re.compile(rb'"type"\s*:\s*"service_account"'),
    "google-token": re.compile(rb"ya29\.[0-9A-Za-z_-]{16,}"),
}


def check(*, require_git=False):
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    targets = config["tool"]["hatch"]["build"]["targets"]
    paths = sorted(targets["sdist"]["only-include"])
    modules = sorted(targets["wheel"]["only-include"])
    findings, files = [], []
    if not modules or [p for p in paths if p.startswith("s5p_grits/")] != modules:
        findings.append({"issue": "wheel/source package list mismatch"})
    if len(paths) != len(set(paths)):
        findings.append({"issue": "duplicate source path"})
    # A source ZIP has no index, even when extracted inside another checkout.
    git_checked = False
    if (ROOT / ".git").exists():
        try:
            raw = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=ROOT)
        except (OSError, subprocess.CalledProcessError):
            findings.append({"issue": "cannot read Git index"})
        else:
            tracked = set(raw.decode("utf-8", "surrogateescape").split("\0")) - {""}
            approved = set(paths)
            for name in sorted(tracked - approved):
                findings.append({"file": name, "issue": "tracked outside source list"})
            for name in sorted(approved - tracked):
                findings.append({"file": name, "issue": "source path not tracked"})
            git_checked = True
    elif require_git:
        findings.append({"issue": "Git checkout required"})
    for name in sorted(DEMO_SHA256.keys() - set(paths)):
        findings.append({"file": name, "issue": "missing reviewed demo"})
    for name in paths:
        path = ROOT / name
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", name) or ".." in path.parts or Path(name).anchor:
            findings.append({"file": name, "issue": "unsafe path"})
            continue
        if not path.is_file() or path.resolve() != path:
            findings.append({"file": name, "issue": "unsafe-link"})
            continue
        if path.suffix not in {
            ".py",
            ".md",
            ".toml",
            ".yml",
            ".ipynb",
            ".cff",
        } and name not in {"LICENSE", ".gitignore", "assets/logo.svg", *DEMO_SHA256}:
            findings.append({"file": name, "issue": "unexpected file type"})
            continue
        if any(
            part.lower() in FORBIDDEN or part.startswith(".pytest") for part in path.relative_to(ROOT).parts
        ):
            findings.append({"file": name, "issue": "runtime-artifact"})
            continue
        size = path.stat().st_size
        if size > 50 * 1024**2:
            findings.append({"file": name, "issue": "large-file-over-50-MiB"})
            continue
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if name in DEMO_SHA256 and digest != DEMO_SHA256[name]:
            findings.append({"file": name, "issue": "unreviewed demo image"})
        if path.suffix == ".ipynb":
            for cell in json.loads(data)["cells"]:
                if (
                    cell.get("outputs")
                    or cell.get("execution_count") is not None
                    or cell.get("attachments")
                ):
                    findings.append({"file": name, "issue": "notebook-output"})
        if path.suffix == ".md":
            for link in re.findall(r"\]\(([^)]+)\)", data.decode("utf-8")):
                if link.startswith(("https://", "#")):
                    continue
                destination = (path.parent / link.split("#")[0]).resolve()
                if (
                    not destination.is_relative_to(ROOT)
                    or destination.relative_to(ROOT).as_posix() not in paths
                ):
                    findings.append({"file": name, "issue": "link outside source list", "link": link})
        for label, pattern in SIGNATURES.items():
            if pattern.search(data):
                findings.append({"file": name, "issue": label})
        files.append({"path": name, "bytes": size, "sha256": digest})
    return {
        "version": config["project"]["version"],
        "files": files,
        "wheel_modules": modules,
        "findings": findings,
        "file_count": len(files),
        "bytes": sum(item["bytes"] for item in files),
        "git_checked": git_checked,
        "history_scanned": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "dist/public-files.json")
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--require-git", action="store_true", help="Fail outside a Git checkout")
    args = parser.parse_args()
    result = check(require_git=args.require_git)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    if result["findings"]:
        print(json.dumps(result["findings"], indent=2))
        raise SystemExit("Release check failed; no ZIP written")
    if args.zip:
        args.zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(args.zip, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in result["files"]:
                data = (ROOT / item["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise RuntimeError("Source changed after review. Discard the partial ZIP.")
                entry = zipfile.ZipInfo("S5P-GRiTS/" + item["path"])
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
        digest = hashlib.sha256(args.zip.read_bytes()).hexdigest()
        args.zip.with_suffix(args.zip.suffix + ".sha256").write_text(
            f"{digest}  {args.zip.name}\n", encoding="utf-8"
        )
    print(json.dumps({key: result[key] for key in ("file_count", "bytes", "git_checked", "findings")}))


if __name__ == "__main__":
    main()
