# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: package_release | TEMPLATE-VER: 1.0.2
"""package_release｜本地构建与远端 CI 共用的单源打包、布局门禁、PE 版本与 SHA-256 校验脚本。

设计原则：
  * 纯 Python 标准库实现，零外部依赖；
  * 本地 `preflight.py` 与 GitHub Actions `release.yml` 调同一份脚本，根除双轨漂移；
  * 支持 `nested`（唯一稳定 `<APP_ID>/` 顶层目录）与 `flat`（主 exe 位于 zip 根）两种合法布局；
  * 复用 `update_helper` 的 Zip Slip 校验与 `resolve_staged_dir` 规则做同源解压布局复核；
  * Windows 下通过私有 `ctypes.WinDLL("version")` 读取 PE `VS_FIXEDFILEINFO` 核验 `FileVersion` / `ProductVersion`。
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_HERE = Path(__file__).resolve()
_TPL_ROOT = _HERE.parents[1]
if str(_TPL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TPL_ROOT))

from update_helper import update_helper as _uh  # noqa: E402

_DETERMINISTIC_ZIP_TIME = (2024, 1, 1, 0, 0, 0)


class _VSFixedFileInfo(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wintypes.DWORD),
        ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD),
        ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD),
        ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD),
        ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD),
        ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


def _quad_from_ms_ls(ms: int, ls: int) -> tuple[int, int, int, int]:
    return ((ms >> 16) & 0xFFFF, ms & 0xFFFF, (ls >> 16) & 0xFFFF, ls & 0xFFFF)


def parse_version_quad(version: str) -> tuple[int, int, int, int]:
    """将 `'1.5.2'` / `'1.5.2.0'` 解析为 4 元整数元组。"""
    nums = [int(x) for x in re.findall(r"\d+", str(version or ""))][:4]
    if not nums:
        raise ValueError(f"invalid version string: {version!r}")
    nums += [0] * (4 - len(nums))
    return (nums[0], nums[1], nums[2], nums[3])


def version_matches_pe(expected_version: str, actual_pe_version: str) -> bool:
    """精确比对期望版本号与 PE 四段版本号（如 `'1.5.2'` 匹配 `'1.5.2.0'`）。"""
    if not expected_version or not actual_pe_version:
        return False
    try:
        return parse_version_quad(expected_version) == parse_version_quad(actual_pe_version)
    except ValueError:
        return False


def read_pe_version(exe_path: str | os.PathLike) -> dict[str, str]:
    """读取 Windows PE 可执行文件的 `FileVersion` 与 `ProductVersion`（私有 WinDLL）。"""
    if os.name != "nt":
        return {"file_version": "", "product_version": ""}
    path_str = str(Path(exe_path).resolve())
    if not os.path.isfile(path_str):
        raise FileNotFoundError(f"exe not found for PE version check: {path_str}")
    ver = ctypes.WinDLL("version", use_last_error=True)
    ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    ver.GetFileVersionInfoW.restype = wintypes.BOOL
    ver.VerQueryValueW.argtypes = [
        ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT),
    ]
    ver.VerQueryValueW.restype = wintypes.BOOL

    handle = wintypes.DWORD(0)
    size = ver.GetFileVersionInfoSizeW(path_str, ctypes.byref(handle))
    if not size:
        return {"file_version": "", "product_version": ""}
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(path_str, 0, size, buf):
        return {"file_version": "", "product_version": ""}
    lp_val = ctypes.c_void_p()
    val_len = wintypes.UINT(0)
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(lp_val), ctypes.byref(val_len)):
        return {"file_version": "", "product_version": ""}
    if not lp_val.value or val_len.value < ctypes.sizeof(_VSFixedFileInfo):
        return {"file_version": "", "product_version": ""}
    ffi = ctypes.cast(lp_val, ctypes.POINTER(_VSFixedFileInfo)).contents
    if ffi.dwSignature != 0xFEEF04BD:
        return {"file_version": "", "product_version": ""}
    fv = ".".join(str(x) for x in _quad_from_ms_ls(ffi.dwFileVersionMS, ffi.dwFileVersionLS))
    pv = ".".join(str(x) for x in _quad_from_ms_ls(ffi.dwProductVersionMS, ffi.dwProductVersionLS))
    return {"file_version": fv, "product_version": pv}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_forbidden_files(source_dir: Path, forbid_globs: tuple[str, ...] | list[str]) -> list[str]:
    """扫描源目录是否混入禁止随包分发的文件（如大模型、本地服务端、日志等）。"""
    patterns = [str(p).strip() for p in (forbid_globs or ()) if str(p).strip()]
    if not patterns:
        return []
    hits: list[str] = []
    for item in sorted(source_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(source_dir).as_posix()
        rel_low = rel.lower()
        name_low = item.name.lower()
        for pat in patterns:
            pat_low = pat.lower()
            if fnmatch.fnmatch(name_low, pat_low) or fnmatch.fnmatch(rel_low, pat_low):
                hits.append(rel)
                break
    return hits


def verify_zip_layout_and_safety(
    zip_path: str | os.PathLike,
    app_id: str,
    exe_name: str,
    *,
    layout: str = "nested",
) -> tuple[bool, str]:
    """按模板 OTA 规范校验 zip 的成员路径安全、顶层布局与 `update_helper.resolve_staged_dir` 兼容性。"""
    zp = Path(zip_path)
    if not zp.is_file():
        return False, f"zip file missing: {zp}"
    if layout not in ("nested", "flat"):
        return False, f"unsupported layout: {layout!r} (expected 'nested' or 'flat')"

    with tempfile.TemporaryDirectory(prefix="pkg-verify-") as td:
        td_path = Path(td)
        with zipfile.ZipFile(str(zp), "r") as zf:
            infos = zf.infolist()
            if not infos:
                return False, "zip archive is empty"
            for info in infos:
                try:
                    _uh._validate_zip_member(info.filename, td_path, info, lang="en")
                except RuntimeError as exc:
                    return False, f"zip safety gate failed: {exc}"

            names = [info.filename.replace("\\", "/") for info in infos]
            file_names = [n for n in names if not n.endswith("/")]
            top_entries = sorted({n.split("/")[0] for n in names if n})
            top_folders = sorted({n.split("/")[0] for n in names if "/" in n and n.split("/")[0]})

            if layout == "nested":
                if top_entries != [app_id]:
                    return False, (
                        f"OTA layout gate (nested): zip top-level = {top_entries}, expected [{app_id!r}]"
                    )
                expected_exe = f"{app_id}/{exe_name}"
                if expected_exe not in file_names:
                    return False, f"OTA layout gate (nested): {expected_exe} missing from zip"
            else:
                bad_folders = [f for f in top_folders if re.search(r"\d", f)]
                if bad_folders:
                    return False, (
                        f"OTA layout gate (flat): version-looking top-level folders: {bad_folders}"
                    )
                if exe_name not in file_names:
                    return False, f"OTA layout gate (flat): {exe_name} missing from zip root"

            # 同源验证 update_helper.resolve_staged_dir（仅创建骨架条目验证解析，避免全量解压大包耗时）
            for rel in file_names:
                parts = [p for p in rel.split("/") if p]
                if len(parts) == 1 and parts[0] == exe_name:
                    (td_path / exe_name).write_bytes(b"")
                elif len(parts) == 2 and parts[1] == exe_name:
                    (td_path / parts[0]).mkdir(parents=True, exist_ok=True)
                    (td_path / parts[0] / exe_name).write_bytes(b"")
                elif len(parts) >= 2:
                    (td_path / parts[0]).mkdir(parents=True, exist_ok=True)

            try:
                resolved = _uh.resolve_staged_dir(td_path, exe_name=exe_name)
            except RuntimeError as exc:
                return False, f"resolve_staged_dir gate failed: {exc}"
            expected_resolved = (td_path / app_id) if layout == "nested" else td_path
            if resolved.resolve() != expected_resolved.resolve():
                return False, (
                    f"resolve_staged_dir mismatch: got {resolved}, expected {expected_resolved}"
                )
    return True, "ok"


def package_release(
    source_dir: str | os.PathLike,
    output_zip: str | os.PathLike,
    app_id: str,
    version: str,
    *,
    layout: str = "nested",
    exe_name: str | None = None,
    forbid_globs: tuple[str, ...] | list[str] = (),
    verify_pe: bool = True,
    write_sha256: bool = True,
) -> dict:
    """将打包产物目录组装为确定性发布 `.zip` 与 `.sha256`，并执行全部发布前门禁。"""
    src = Path(source_dir).resolve()
    out_zip = Path(output_zip).resolve()
    exe = exe_name or f"{app_id}.exe"

    if layout not in ("nested", "flat"):
        raise ValueError(f"unsupported layout {layout!r}; expected 'nested' or 'flat'")
    if not src.is_dir():
        raise FileNotFoundError(f"source release directory does not exist: {src}")
    exe_path = src / exe
    if not exe_path.is_file():
        raise FileNotFoundError(f"main executable missing from release dir: {exe_path}")

    forbidden_hits = check_forbidden_files(src, forbid_globs)
    if forbidden_hits:
        raise RuntimeError(
            f"forbidden deliverable(s) found in {src}: {', '.join(forbidden_hits[:10])}"
        )

    pe_info = {"file_version": "", "product_version": ""}
    if verify_pe and os.name == "nt":
        pe_info = read_pe_version(exe_path)
        if not version_matches_pe(version, pe_info["file_version"]):
            raise RuntimeError(
                f"PE version gate failed: FileVersion={pe_info['file_version']!r}, expected {version!r}"
            )

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_zip.with_suffix(out_zip.suffix + ".tmp")
    file_count = 0
    try:
        with zipfile.ZipFile(str(tmp_zip), "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(src.rglob("*"), key=lambda p: p.relative_to(src).as_posix().lower()):
                if item.is_symlink():
                    raise RuntimeError(f"refusing to package symlink inside release dir: {item.relative_to(src)}")
                if not item.is_file():
                    continue
                rel = item.relative_to(src).as_posix()
                arcname = f"{app_id}/{rel}" if layout == "nested" else rel
                zi = zipfile.ZipInfo(arcname, date_time=_DETERMINISTIC_ZIP_TIME)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o100644 << 16
                zf.writestr(zi, item.read_bytes())
                file_count += 1
        # 先对临时 zip 完成全量安全与布局校验，通过后再原子替换为正式 out_zip
        ok, detail = verify_zip_layout_and_safety(tmp_zip, app_id, exe, layout=layout)
        if not ok:
            raise RuntimeError(detail)
        os.replace(tmp_zip, out_zip)
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass

    digest = _sha256_file(out_zip).upper()
    sha_path = Path(str(out_zip) + ".sha256")
    if write_sha256:
        sha_text = f"{digest}  {out_zip.name}\n"
        sha_path.write_text(sha_text, encoding="utf-8")
        ok_sha, msg_sha = _uh.verify_zip_sha256(out_zip, sha_path.read_text(encoding="utf-8"), lang="en")
        if not ok_sha:
            raise RuntimeError(f"sha256 read-back verification failed: {msg_sha}")

    return {
        "zip_path": str(out_zip),
        "sha256_path": str(sha_path) if write_sha256 else "",
        "sha256": digest,
        "size_bytes": out_zip.stat().st_size,
        "file_count": file_count,
        "file_version": pe_info["file_version"],
        "product_version": pe_info["product_version"],
        "layout": layout,
    }


def _read_app_params_field(tool_dir: Path, field: str) -> str:
    candidates = [tool_dir / "src" / "app_params.py"]
    if field == "VERSION":
        candidates.append(tool_dir / "src" / "main.py")
    pat = re.compile(rf'^{re.escape(field)}\s*=\s*"([^"]+)"', re.M)
    for p in candidates:
        if not p.is_file():
            continue
        m = pat.search(p.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    return ""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Single-source release zip packager + OTA layout / PE version / SHA-256 gate"
    )
    ap.add_argument("--source-dir", default="", help="Packaged release directory (default: release/<app_id>-<version>)")
    ap.add_argument("--output-zip", default="", help="Output zip path (default: release/<app_id>-<version>-windows-x64.zip)")
    ap.add_argument("--tool-dir", default=".", help="Tool repository root (used to auto-read app_params.py)")
    ap.add_argument("--app-id", default="", help="Stable APP_ID (auto-read from src/app_params.py if omitted)")
    ap.add_argument("--version", default="", help="Expected semver VERSION (auto-read from src/app_params.py if omitted)")
    ap.add_argument("--exe-name", default="", help="Main executable filename (default: <app_id>.exe)")
    ap.add_argument("--layout", choices=("nested", "flat"), default="nested", help="Zip layout style")
    ap.add_argument("--forbid-glob", action="append", default=[], help="Glob pattern forbidden in packaged deliverable")
    ap.add_argument("--no-pe-check", action="store_true", help="Skip Win32 PE FileVersion check (for non-exe synthetic tests)")
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    tool_dir = Path(args.tool_dir).resolve()
    app_id = args.app_id or _read_app_params_field(tool_dir, "APP_ID")
    version = args.version or _read_app_params_field(tool_dir, "VERSION")
    exe_name = args.exe_name or _read_app_params_field(tool_dir, "EXE_NAME") or (f"{app_id}.exe" if app_id else "")
    if not app_id or not version:
        print("[ERROR] --app-id and --version are required (or must exist in src/app_params.py)", file=sys.stderr)
        return 2

    src_dir = Path(args.source_dir) if args.source_dir else (tool_dir / "release" / f"{app_id}-{version}")
    out_zip = (
        Path(args.output_zip)
        if args.output_zip
        else (tool_dir / "release" / f"{app_id}-{version}-windows-x64.zip")
    )

    try:
        info = package_release(
            src_dir,
            out_zip,
            app_id,
            version,
            layout=args.layout,
            exe_name=exe_name,
            forbid_globs=args.forbid_glob,
            verify_pe=not args.no_pe_check,
        )
    except Exception as exc:
        print(f"[ERROR] package_release failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(
            f"[OK] packaged {Path(info['zip_path']).name} "
            f"(layout={info['layout']}, files={info['file_count']}, "
            f"bytes={info['size_bytes']:,}, pe={info['file_version'] or 'skipped'}, "
            f"sha256={info['sha256'][:12]}...)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
