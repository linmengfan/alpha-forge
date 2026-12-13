"""Package portable source only; never include local data or credentials."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIRECTORIES = ("backend/app", "backend/stock_shared", "backend/tests", "frontend/src", "frontend/public", "deploy")
FILES = (
    ".gitignore", ".dockerignore", "Dockerfile", "LICENSE", "NOTICE", "README.md", "VERSION",
    "backend/pyproject.toml", "backend/uv.lock", "frontend/package.json", "frontend/pnpm-lock.yaml",
    "frontend/index.html", "frontend/postcss.config.js", "frontend/tailwind.config.ts",
    "frontend/tsconfig.json", "frontend/tsconfig.node.json", "frontend/vite.config.ts",
)
EXCLUDED = {".git", ".private", "data", "dist", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}


def source_files():
    paths = {ROOT / name for name in FILES}
    for name in DIRECTORIES:
        for folder, dirs, files in os.walk(ROOT / name, followlinks=False):
            base = Path(folder)
            dirs[:] = [d for d in dirs if d not in EXCLUDED and not d.startswith(".venv") and not (base / d).is_symlink()]
            for name in files:
                path = base / name
                lower = name.lower()
                if path.is_symlink() or lower.startswith(".env") or lower.endswith((".env", ".pem", ".key", ".pyc", ".tsbuildinfo")):
                    continue
                paths.add(path)
    return sorted(p for p in paths if p.is_file() and not p.is_symlink())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True, help="Unique package label, e.g. 20261111-handoff")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", args.label):
        parser.error("label must contain only letters, digits, dots, underscores and hyphens")
    out = ROOT / "deploy" / "dist"
    out.mkdir(parents=True, exist_ok=True)
    stem = out / f"alpha-forge-source-{args.label}"
    archive = Path(str(stem) + ".tar.gz")
    portable = Path(str(stem) + ".zip")
    if archive.exists() or portable.exists():
        parser.error("package already exists; choose a new label")
    paths = source_files()
    with tarfile.open(archive, "w:gz") as tar, zipfile.ZipFile(portable, "x", zipfile.ZIP_DEFLATED) as zip_file:
        for path in paths:
            relative = path.relative_to(ROOT).as_posix()
            tar.add(path, arcname=relative, recursive=False)
            zip_file.write(path, arcname=relative)
    checksums = []
    for package in (archive, portable):
        checksums.append(f"{hashlib.sha256(package.read_bytes()).hexdigest()}  {package.name}")
        print(f"{package.name}: {package.stat().st_size:,} bytes, {len(paths)} files")
    Path(str(stem) + ".sha256").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    print("Source only: credentials, datasets, build output and virtual environments are excluded.")


if __name__ == "__main__":
    main()
