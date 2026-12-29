# -*- coding: utf-8 -*-
"""build.bat 版本解析与脚手架字节卫生的端到端回归脚本（模板专属）。

将模板 `build.bat` 填入占位符放入隔离临时工具骨架，由真实 `cmd.exe` 执行并验证：
  1. 两步式解析 + 带行尾中文注释的 VERSION 行：必须解析出精确版本号 `1.4.0`；
  2. 预置同版本构建目录 `release\\e2etool-1.4.0`：必须识别已存在并清理重建（哨兵文件被移除）；
  3. 反向（旧式 `tokens=2,*`）：行尾注释会被吞入版本号，解析结果不再等于 `1.4.0`；
  4. 反向 × 预置目录：旧式写法无法识别真实目录，既不输出已存在提示也不移除哨兵文件；
  5. 字节卫生校验：`build_release/` 下全部 `.bat` 必须为 CRLF、无 TAB、纯 ASCII；
  6. `release.bat` 静态校验：使用两步式版本解析，且标签查重不含双 `v` 前缀。

用法：`python my-diy-tool-template/build_release/verify_build_bat.py`（退出码 0 表示全部通过）。
"""
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from temp_kit import rmtree_cleanup, scratch_dir  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = Path(__file__).resolve().parent
TPL_BAT = HERE / "build.bat"
TPL_RELEASE_BAT = HERE / "release.bat"
APP_ID = "e2etool"
APP_UC = "E2ETOOL"
VERSION_LINE = 'VERSION = "1.4.0"  # 发版时才改'

_FINDSTR = b"%SystemRoot%\\System32\\findstr.exe"
_GOOD = (
    b"for /f \"tokens=2 delims==\" %%a in ('" + _FINDSTR + b" /b /c:\"VERSION = \" "
    b"src" + b"\\" + b"app_params.py') do set VERSION=%%a\r\n"
    b"if defined VERSION for /f \"tokens=1\" %%a in (\"%VERSION:\"=%\") do set VERSION=%%a\r\n"
)
_BAD = (
    b"for /f \"tokens=2,* delims==\" %%a in ('" + _FINDSTR + b" /b /c:\"VERSION = \" "
    b"src" + b"\\" + b"app_params.py') do set VERSION=%%a\r\n"
)


def _instantiate(dst: Path, old_parse: bool) -> None:
    """按模板约定替换占位符；`old_parse=True` 用于构造旧写法反向样本。"""
    raw = TPL_BAT.read_bytes()
    body = raw.replace(b"<APP_ID_UC>", APP_UC.encode()).replace(b"<APP_ID>", APP_ID.encode())
    if old_parse:
        assert _GOOD in body, "模板 build.bat 的两步式解析行与回归常量不符，请同步更新"
        body = body.replace(_GOOD, _BAD)
    dst.write_bytes(body)


def _make_tool(root: Path, old_parse: bool, planted: bool) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "app_params.py").write_text(VERSION_LINE + "\n", encoding="utf-8")
    (root / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    sentinel = root / "release" / ("%s-1.4.0" % APP_ID) / "stale.txt"
    if planted:
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("old", encoding="utf-8")
    _instantiate(root / "build.bat", old_parse)
    return sentinel


def _run(root: Path):
    proc = subprocess.run(["cmd", "/c", str(root / "build.bat"), "nopause"],
                          capture_output=True)
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    return proc.returncode, [
        ln.strip() for ln in out.splitlines()
        if ln.strip().startswith(("[VERSION]", "[INFO]", "[ERROR]"))
    ]


def _byte_hygiene_failures(root: Path) -> list:
    """扫描 `root` 下全部 `.bat` 文件，校验 CRLF、无 TAB、纯 ASCII。"""
    out = []
    for p in sorted(root.rglob("*.bat")):
        if any(part in {".git", "__pycache__", "release", "build", "dist"} for part in p.parts):
            continue
        data = p.read_bytes()
        line, lf, tab, nonascii = 1, [], [], []
        for i, b in enumerate(data):
            if b == 0x0A:
                if i == 0 or data[i - 1] != 0x0D:
                    lf.append(line)
                line += 1
            elif b == 0x09:
                tab.append(line)
            elif b > 0x7F and (not nonascii or nonascii[-1] != line):
                nonascii.append(line)
        if lf:
            out.append("%s: LF-only 行 %d 处（首见第 %d 行）" % (p.name, len(lf), lf[0]))
        if tab:
            out.append("%s: 含 0x09 TAB（第 %s 行）"
                       % (p.name, ",".join(str(n) for n in tab[:6])))
        if nonascii:
            out.append("%s: 非 ASCII（第 %s 行）"
                       % (p.name, ",".join(str(n) for n in nonascii[:6])))
    return out


def _check_release_bat(base: Path) -> list[str]:
    """校验模板 `release.bat` 静态规范并用真 `cmd.exe` 验证 `PF_EXTRA` 展开（无括号块吞参）。"""
    issues = []
    if not TPL_RELEASE_BAT.is_file():
        return ["缺少 build_release/release.bat"]
    text = TPL_RELEASE_BAT.read_text(encoding="ascii", errors="replace")
    if "v%TAG%" in text:
        issues.append("release.bat 存在双前缀 v%TAG%")
    if "refs/tags/%TAG%" not in text:
        issues.append("release.bat 未使用 refs/tags/%TAG% 校验已有标签")
    if "ls-remote --tags origin" not in text:
        issues.append("release.bat 缺少远端标签查重（ls-remote --tags origin）")
    if "preflight.py" not in text:
        issues.append("release.bat 未调用 build_release/preflight.py 预检门禁")
    if "git status --porcelain" not in text:
        issues.append("release.bat 缺少脏工作区与未追踪文件拦截")
    if 'tokens=2 delims==' not in text or 'tokens=1' not in text:
        issues.append("release.bat 未使用两步式 VERSION 解析")
    # 真 cmd.exe 实跑校验：抽取 release.bat 的 preflight 段落，验证 %PF_EXTRA% 非空展开
    probe_dir = base / "release_bat_probe"
    (probe_dir / "src" / "template" / "build_release").mkdir(parents=True)
    (probe_dir / "src" / "template" / "build_release" / "preflight.py").write_text(
        "import json, sys\nprint('CAPTURED_ARGS=' + json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    start_idx = text.find("if defined SKIP_PREFLIGHT goto :skip_preflight")
    end_idx = text.find("\n:after_preflight")
    if start_idx < 0 or end_idx < 0:
        issues.append("release.bat 缺少 flat goto 结构的 :skip_preflight/:after_preflight 段落")
    else:
        snippet = (
            "@echo off\r\n"
            "setlocal EnableExtensions\r\n"
            f"cd /d \"{probe_dir}\"\r\n"
            f"set \"PY={sys.executable}\"\r\n"
            "set \"RELEASE_LAYOUT=flat\"\r\n"
            "set \"SKIP_PREFLIGHT=\"\r\n"
            "set \"SKIP_CI_CHECK=1\"\r\n"
            + text[start_idx:end_idx]
            + "\r\n:after_preflight\r\n"
            + "exit /b 0\r\n"
        )
        probe_bat = probe_dir / "probe_rel.bat"
        probe_bat.write_bytes(snippet.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
        proc = subprocess.run(["cmd", "/c", str(probe_bat)], capture_output=True)
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        if proc.returncode != 0 or "--check-remote-ci" not in out or "--skip-ci-check" not in out or "flat" not in out:
            issues.append(f"release.bat 真 cmd 展开 PF_EXTRA 异常: rc={proc.returncode} out={out.strip()!r}")

    # 完整真 cmd.exe 实跑校验：在隔离临时 git 仓中执行整份 release.bat --dry-run --skip-preflight，
    # 拦截任意 if (...) 括号块内未转义括号等 cmd 解析崩溃（EXIT=255）。
    full_repo = base / "release_bat_full"
    bare_origin = base / "release_bat_origin.git"
    (full_repo / "src").mkdir(parents=True)
    (full_repo / "src" / "main.py").write_text('VERSION = "1.2.3"  # comment\n', encoding="utf-8")
    (full_repo / "release.bat").write_bytes(TPL_RELEASE_BAT.read_bytes())
    subprocess.run(["git", "init", "--bare", "-q", str(bare_origin)], check=True)
    subprocess.run(["git", "-C", str(full_repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(full_repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(full_repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(full_repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(full_repo), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(full_repo), "remote", "add", "origin", str(bare_origin)], check=True)
    subprocess.run(["git", "-C", str(full_repo), "push", "-q", "-u", "origin", "main"], check=True)
    full_proc = subprocess.run(
        ["cmd", "/c", str(full_repo / "release.bat"), "--dry-run", "--skip-preflight"],
        cwd=str(full_repo),
        capture_output=True,
    )
    full_out = (full_proc.stdout + full_proc.stderr).decode("utf-8", "replace")
    if full_proc.returncode != 0 or "[DRY-RUN] All gates passed" not in full_out or "[VERSION] 1.2.3" not in full_out:
        issues.append(f"release.bat 整文件真 cmd --dry-run 实跑失败: rc={full_proc.returncode} out={full_out.strip()!r}")
    return issues


def main() -> int:
    if not TPL_BAT.exists():
        print("[FAIL] 找不到 %s" % TPL_BAT)
        return 1
    base = scratch_dir("verify-build-bat")
    failed = 0
    hygiene = _byte_hygiene_failures(HERE)
    failed += len(hygiene)
    print("[%s] 字节卫生（CRLF/无TAB/纯ASCII）: %s"
          % ("PASS" if not hygiene else "FAIL", "；".join(hygiene) if hygiene else "OK"))

    try:
        rel_issues = _check_release_bat(base)
        failed += len(rel_issues)
        print("[%s] release.bat 标签、解析与真 cmd 展开校验: %s"
              % ("PASS" if not rel_issues else "FAIL", "；".join(rel_issues) if rel_issues else "OK"))
        cases = (
            ("case1", "样本 1：两步式 + 行尾注释", False, False, "1.4.0"),
            ("case2", "样本 2：预置同版本目录被识别并清理重建", False, True, "1.4.0"),
            ("case3", "样本 3：反向验证旧 tokens=2,* 吞入注释", True, False, "1.4.0"),
            ("case4", "样本 4：反向验证旧写法无法识别预置目录", True, True, "1.4.0"),
        )
        for dirname, label, old, planted, want_ver in cases:
            root = base / dirname
            sentinel = _make_tool(root, old, planted)
            rc, lines = _run(root)
            ver_line = next((l for l in lines if l.startswith("[VERSION]")), "")
            parsed = ver_line[len("[VERSION] "):].split("  release:")[0].strip() if ver_line else ""
            target_rel = "release\\%s-%s" % (APP_ID, want_ver)
            recognized_existing = any(
                l.startswith("[INFO]") and target_rel in l and "exists - will be removed" in l
                for l in lines
            )
            sentinel_cleared = not sentinel.exists()
            if old and planted:
                ok = parsed != want_ver and not recognized_existing and not sentinel_cleared
                detail = "解析=%r；识别同版本目录=%s；哨兵被清除=%s" % (parsed, recognized_existing, sentinel_cleared)
            elif old:
                ok = parsed != want_ver
                detail = "解析=%r（应≠%s）" % (parsed, want_ver)
            elif planted:
                ok = parsed == want_ver and recognized_existing and sentinel_cleared
                detail = "解析=%r；识别同版本目录=%s；哨兵被清除=%s" % (parsed, recognized_existing, sentinel_cleared)
            else:
                ok = parsed == want_ver
                detail = "解析=%r" % parsed
            failed += 0 if ok else 1
            print("[%s] %s rc=%s  %s" % ("PASS" if ok else "FAIL", label, rc, detail))
    finally:
        if not rmtree_cleanup(base):
            failed += 1
        # 若父临时根为空则顺手移除，保持系统 %TEMP% 零残留
        try:
            if base.parent.exists() and not any(base.parent.iterdir()):
                base.parent.rmdir()
        except OSError:
            pass
    print("[verify_build_bat] " + ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
