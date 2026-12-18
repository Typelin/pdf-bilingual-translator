"""Build the end-user zip: one folder with the launcher, app code, guide and licence.

python tests/build_package.py <output.zip>

Nothing machine-specific goes in: no runtime/, data/, caches, logs, keys or test data.
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "PDF雙語翻譯工具"
FILES = ["啟動翻譯工具.bat", "關閉翻譯工具.bat", "使用說明.md", "CHANGELOG.md", "AGPL-3.0.txt"]
SKIP_DIRS = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".tmp"}


def entries():
    for name in FILES:
        yield ROOT / name, f"{TOP}/{name}"
    for path in sorted((ROOT / "app").rglob("*")):
        rel = path.relative_to(ROOT)
        if path.is_dir() or SKIP_DIRS & set(rel.parts) or path.suffix in SKIP_SUFFIX:
            continue
        yield path, f"{TOP}/{rel.as_posix()}"


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    count = size = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path, arc in entries():
            data = path.read_bytes()
            if path.suffix in (".bat", ".ps1"):  # cmd.exe needs CRLF line endings
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            if path.suffix == ".ps1" and not data.startswith(b"\xef\xbb\xbf"):
                data = b"\xef\xbb\xbf" + data  # Windows PowerShell 5.1 reads BOM-less UTF-8 as ANSI
            info = zipfile.ZipInfo(arc, date_time=(2026, 12, 17, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
            count += 1
            size += len(data)
    for bad in ("runtime/", "data/", ".qa/", "secrets", ".env", "server.json"):
        with zipfile.ZipFile(tmp) as z:
            assert not any(bad in n for n in z.namelist()), bad
    tmp.replace(out)
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"{out}\n  {count} 個檔案，解壓後 {size / 1048576:.1f} MB，壓縮檔 {out.stat().st_size / 1048576:.1f} MB\n  SHA-256 {digest}")


if __name__ == "__main__":
    main()
