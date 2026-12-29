# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: repo_gate | TEMPLATE-VER: 1.1.0
"""repo_gate｜与 sync_check.py 配套的轻量级只读工具仓工程校验脚本。

只读检查与模板仓同级（或由 --roots 指定）的工具仓，不写入任何磁盘文件，覆盖 7 项高价值校验：
  1. CI 测试全覆盖：`.github/workflows/tests.yml` 须覆盖全部 `tests/test_*.py`；
  2. 仓库追踪卫生：`.gitignore` 完备，git 追踪文件不含 `.cache/*.log`、`build/`、`dist/`、`release/`、`*.ico`、`*.log`；
  3. 版本文档同步：`CHANGELOG.md` 与源码 `VERSION` 对齐，带版本号的 `README` 标题不过时；
  4. 双语词表校验：`locales/zh.json` 与 `locales/en.json` 键集齐平、无空译文、中英文混排留空格；
  5. `.bat` 字节卫生与安全命令：CRLF、无 TAB、纯 ASCII、禁止硬编码盘符绝对路径、外部系统命令用全路径；
  6. 工作流 CLI 真参数与退出码守卫：`.github/workflows/*.yml` 中调用的模板脚本参数须通过真实 `argparse` 校验，且 `release.yml` 关键原生命令后带 `$LASTEXITCODE` 检查；
  7. `tests/_cleanup.py` 跨仓逐字节一致。

用法：
  python repo_gate.py                         # 检查与模板仓同级且含 src/template 的工具仓
  python repo_gate.py --roots dsh-helper      # 仅检查指定工具仓
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TEMPLATE_DIR = Path(__file__).resolve().parent
PARENT = TEMPLATE_DIR.parent

_CJK_LATIN_RE = re.compile(r"[\u4e00-\u9fff][A-Za-z]|[A-Za-z][\u4e00-\u9fff]")
_STRIP_TOKENS_RE = re.compile(r"https?://\S+|\{[^}]+\}|%[sd]|`[^`]+`|\\n")
_HARDCODED_ABS_RE = re.compile(r'(?<![A-Za-z0-9_%])[A-Za-z]:\\')
_BARE_SYS_CMDS = ("powershell", "findstr", "robocopy", "tasklist")
_README_VER_RE = re.compile(r"\bv(\d+\.\d+\.\d+)\b")
_VERSION_LINE_RE = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.M)


def _git(repo: Path, *args: str) -> tuple[int, str]:
    r = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return r.returncode, (r.stdout or "").strip()


def default_roots(parent: Path = PARENT, template_name: str = TEMPLATE_DIR.name) -> list[str]:
    """发现与模板仓同级且含 `src/template` 的工具仓目录名。"""
    out = []
    for p in sorted(parent.iterdir()):
        if p.is_dir() and p.name != template_name and (p / "src" / "template").exists():
            out.append(p.name)
    return out


def _read_source_version(tool: Path) -> str | None:
    for rel in ("src/app_params.py", "src/main.py"):
        p = tool / rel
        if not p.is_file():
            continue
        m = _VERSION_LINE_RE.search(p.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    return None


def check_ci_tests_coverage(tool: Path) -> tuple[bool, list[str]]:
    """校验 1：`.github/workflows/tests.yml` 覆盖全部 `tests/test_*.py`。"""
    tests_dir = tool / "tests"
    wf = tool / ".github" / "workflows" / "tests.yml"
    test_files = sorted(p.name for p in tests_dir.glob("test_*.py")) if tests_dir.is_dir() else []
    if not test_files or not wf.is_file():
        return True, []
    text = wf.read_text(encoding="utf-8", errors="replace")
    if "test_*.py" in text or "pytest" in text or "unittest discover" in text:
        return True, []
    missing = [fn for fn in test_files if fn not in text]
    if missing:
        return False, [f"[FAIL] {tool.name} [ci-tests-coverage]: tests.yml 漏跑 {len(missing)} 个测试: {', '.join(missing)}"]
    return True, []


def check_git_hygiene(tool: Path) -> tuple[bool, list[str]]:
    """校验 2：`.gitignore` 存在且 git 追踪文件不含构建缓存、日志或生成的 `.ico`。"""
    issues: list[str] = []
    if not (tool / ".gitignore").is_file():
        issues.append(f"[FAIL] {tool.name} [git-hygiene]: 缺少 .gitignore")
    if (tool / ".git").exists():
        rc, out = _git(tool, "ls-files")
        if rc == 0:
            bad = []
            for rel in out.splitlines():
                norm = rel.replace("\\", "/")
                if any(norm.startswith(pfx) for pfx in (".cache/", "build/", "dist/", "release/", "log/")):
                    bad.append(norm)
                elif norm.endswith(".ico") or norm.endswith(".log"):
                    bad.append(norm)
            if bad:
                issues.append(f"[FAIL] {tool.name} [git-hygiene]: 追踪了不应入库的构建/缓存/日志文件: {', '.join(bad[:8])}")
    return (not issues), issues


def check_version_docs_sync(tool: Path) -> tuple[bool, list[str]]:
    """校验 3：`CHANGELOG.md` 与带版本号的 `README` 标题须与源码 `VERSION` 一致。"""
    ver = _read_source_version(tool)
    if not ver:
        return True, []
    issues: list[str] = []
    ok = True
    changelog = tool / "CHANGELOG.md"
    if changelog.is_file():
        headings = [
            ln.strip() for ln in changelog.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.startswith("## ")
        ]
        top_two = headings[:2]
        if not any(ver in h for h in top_two):
            ok = False
            top_disp = top_two[0] if top_two else "(empty)"
            issues.append(f"[FAIL] {tool.name} [version-docs-sync]: CHANGELOG 顶部节 {top_disp!r} 未包含当前版本 {ver}")
        elif (tool / ".git").exists():
            rc_t, tag = _git(tool, "describe", "--tags", "--abbrev=0")
            if rc_t == 0 and tag:
                rc_c, ahead = _git(tool, "rev-list", "--count", f"{tag}..HEAD")
                if rc_c == 0 and ahead.isdigit() and int(ahead) > 0:
                    if not (headings and "unreleased" in headings[0].lower()):
                        issues.append(
                            f"[WARN] {tool.name} [version-docs-sync]: {tag} 之后有 {ahead} 个未发版提交，CHANGELOG 顶部未挂 Unreleased 节"
                        )
    for fn in ("README.md", "README.zh-CN.md"):
        p = tool / fn
        if not p.is_file():
            continue
        first_line = p.read_text(encoding="utf-8", errors="replace").splitlines()[:1]
        if not first_line:
            continue
        m = _README_VER_RE.search(first_line[0])
        if m and m.group(1) != ver:
            ok = False
            issues.append(f"[FAIL] {tool.name} [version-docs-sync]: {fn} 标题版本 v{m.group(1)} 与源码版本 {ver} 不一致")
    return ok, issues


def check_locales_consistency(tool: Path) -> tuple[bool, list[str]]:
    """校验 4：`locales/zh.json` 与 `en.json` 键齐平、无空译文且中文混排留空格。"""
    zh_p = tool / "locales" / "zh.json"
    en_p = tool / "locales" / "en.json"
    if not zh_p.is_file() and not en_p.is_file():
        return True, []
    if not zh_p.is_file() or not en_p.is_file():
        return False, [f"[FAIL] {tool.name} [locales-consistency]: locales/zh.json 或 en.json 缺失"]
    try:
        zh = json.loads(zh_p.read_text(encoding="utf-8"))
        en = json.loads(en_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"[FAIL] {tool.name} [locales-consistency]: JSON 解析失败: {exc}"]
    issues: list[str] = []
    only_zh = sorted(set(zh) - set(en))
    only_en = sorted(set(en) - set(zh))
    empty_en = sorted(k for k, v in en.items() if not str(v).strip())
    if only_zh:
        issues.append(f"[FAIL] {tool.name} [locales-consistency]: en.json 缺键 ({len(only_zh)}): {', '.join(only_zh[:6])}")
    if only_en:
        issues.append(f"[FAIL] {tool.name} [locales-consistency]: zh.json 缺键 ({len(only_en)}): {', '.join(only_en[:6])}")
    if empty_en:
        issues.append(f"[FAIL] {tool.name} [locales-consistency]: en.json 空译文 ({len(empty_en)}): {', '.join(empty_en[:6])}")
    spacing_bad = []
    for k, v in zh.items():
        cleaned = _STRIP_TOKENS_RE.sub(" ", str(v))
        if _CJK_LATIN_RE.search(cleaned):
            spacing_bad.append(k)
    if spacing_bad:
        issues.append(
            f"[FAIL] {tool.name} [locales-consistency]: zh.json 中英文混排缺空格 ({len(spacing_bad)}): {', '.join(spacing_bad[:6])}"
        )
    return (not issues), issues


def check_bat_hygiene_and_safety(tool: Path) -> tuple[bool, list[str]]:
    """校验 5：`.bat` 纯 ASCII / CRLF / 无 TAB、禁硬编码盘符绝对路径、外部系统命令用全路径。"""
    issues: list[str] = []
    skip_dirs = {".git", "__pycache__", "release", "build", "dist", ".cache", "template"}
    for bat in sorted(tool.rglob("*.bat")):
        if any(part in skip_dirs for part in bat.parts):
            continue
        rel = bat.relative_to(tool).as_posix()
        data = bat.read_bytes()
        line_no, lf, tab, nonascii = 1, [], [], []
        for idx, b in enumerate(data):
            if b == 0x0A:
                if idx == 0 or data[idx - 1] != 0x0D:
                    lf.append(line_no)
                line_no += 1
            elif b == 0x09:
                tab.append(line_no)
            elif b > 0x7F and (not nonascii or nonascii[-1] != line_no):
                nonascii.append(line_no)
        if lf:
            issues.append(f"[FAIL] {tool.name} [bat-hygiene]: {rel} 含 LF-only 行 {len(lf)} 处（首见第 {lf[0]} 行）")
        if tab:
            issues.append(f"[FAIL] {tool.name} [bat-hygiene]: {rel} 含 TAB（第 {','.join(map(str, tab[:6]))} 行）")
        if nonascii:
            issues.append(f"[FAIL] {tool.name} [bat-hygiene]: {rel} 含非 ASCII 字节（第 {','.join(map(str, nonascii[:6]))} 行）")

        lines = data.decode("utf-8", errors="replace").splitlines()
        hardcoded_lines = []
        bare_hits = []
        for idx, raw_ln in enumerate(lines, 1):
            s = raw_ln.strip()
            low = s.lower()
            if not s or low == "rem" or low.startswith("rem ") or s.startswith("::"):
                continue
            if _HARDCODED_ABS_RE.search(s) and not low.startswith("echo "):
                hardcoded_lines.append(str(idx))
            if not low.startswith("echo "):
                for cmd in _BARE_SYS_CMDS:
                    if re.search(rf"(?<![\\/.])\b{cmd}(?:\.exe)?\b", s, re.I):
                        bare_hits.append(f"第{idx}行:{cmd}")
        if hardcoded_lines:
            issues.append(
                f"[FAIL] {tool.name} [bat-safety]: {rel} 含硬编码本机盘符绝对路径（第 {','.join(hardcoded_lines[:6])} 行）"
            )
        if bare_hits:
            issues.append(
                f"[FAIL] {tool.name} [bat-safety]: {rel} 使用裸名系统命令（须用 %SystemRoot%\\System32 全路径）: {', '.join(bare_hits[:6])}"
            )
    return (not issues), issues


def _load_template_parsers() -> dict[str, object]:
    """懒加载公共模板关键 CLI 脚本的真实 `build_parser()`，确保工作流参数校验与实现单一事实源。"""
    if str(TEMPLATE_DIR) not in sys.path:
        sys.path.insert(0, str(TEMPLATE_DIR))
    from build_release import package_release, preflight  # noqa: E402
    from ota_test import run_local_ota_rehearsal  # noqa: E402

    return {
        "package_release.py": package_release.build_parser,
        "run_local_ota_rehearsal.py": run_local_ota_rehearsal.build_parser,
        "preflight.py": preflight.build_parser,
    }


def _join_workflow_commands(text: str) -> list[tuple[int, str]]:
    """合并工作流中 PowerShell 反引号（`）与 Shell 反斜杠（\\）续行命令，返回 `(起始行号, 合并命令行)`。"""
    raw_lines = text.splitlines()
    logical: list[tuple[int, str]] = []
    idx = 0
    while idx < len(raw_lines):
        start_ln = idx + 1
        cur = raw_lines[idx]
        while cur.rstrip().endswith(("`", "\\")) and (idx + 1) < len(raw_lines):
            cur = cur.rstrip()[:-1].rstrip() + " " + raw_lines[idx + 1].strip()
            idx += 1
        logical.append((start_ln, cur))
        idx += 1
    return logical


def _extract_script_tokens(cmd_line: str, script_name: str) -> list[str] | None:
    """从合并后的工作流命令行中定位模板脚本调用并替换 `${{ ... }}` / `$var` 占位符，返回 argv 片段。"""
    stripped = cmd_line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    m = re.search(rf"src[/\\]template[/\\][^\s\"']*{re.escape(script_name)}\b", stripped)
    if not m:
        return None
    tail = stripped[m.end():].strip()
    tail = re.split(r"\s*(?:&&|\|\||;|\|)\s*", tail, maxsplit=1)[0].strip()
    tail = re.sub(r"\$\{\{[^}]+\}\}", "placeholder", tail)
    tail = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*", "placeholder", tail)
    try:
        return shlex.split(tail, posix=True)
    except ValueError:
        return tail.split()


def check_workflow_cli_parity(tool: Path) -> tuple[bool, list[str]]:
    """校验 6：工作流中调用的模板脚本参数须通过真实 `argparse` 解析，且关键命令后带 `$LASTEXITCODE` 守卫。"""
    wf_dir = tool / ".github" / "workflows"
    if not wf_dir.is_dir():
        return True, []
    parsers = _load_template_parsers()
    issues: list[str] = []

    for wf in sorted(wf_dir.glob("*.yml")):
        rel = wf.relative_to(tool).as_posix()
        text = wf.read_text(encoding="utf-8", errors="replace")
        logical = _join_workflow_commands(text)

        for idx, (ln_no, line) in enumerate(logical):
            for script_name, parser_fn in parsers.items():
                tokens = _extract_script_tokens(line, script_name)
                if tokens is None:
                    continue
                err_buf = io.StringIO()
                try:
                    with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(io.StringIO()):
                        parser_fn().parse_args(tokens)
                except SystemExit as exc:
                    if exc.code != 0:
                        detail = " ".join(err_buf.getvalue().strip().splitlines()[-2:])
                        issues.append(
                            f"[FAIL] {tool.name} [workflow-cli-parity]: {rel}:{ln_no} 调用 {script_name} 参数非法: {detail}"
                        )

            if wf.name == "release.yml":
                s = line.strip()
                if s.startswith("#"):
                    continue
                needs_guard = (
                    ("package_release.py" in s)
                    or ("run_local_ota_rehearsal.py" in s)
                    or bool(re.match(r"^gh\s+release\s+create\b", s))
                )
                if needs_guard:
                    lookahead = "\n".join(
                        ln_txt for _, ln_txt in logical[idx + 1 : idx + 6]
                        if ln_txt.strip() and not ln_txt.strip().startswith("#")
                    )
                    if "$LASTEXITCODE" not in lookahead:
                        cmd_tag = s.split()[0] if s.split() else s[:32]
                        issues.append(
                            f"[FAIL] {tool.name} [workflow-cli-parity]: {rel}:{ln_no} 命令 ({cmd_tag}) 后缺少 $LASTEXITCODE 退出码守卫"
                        )
    return (not issues), issues


def check_cleanup_wrapper_parity(tools: list[Path]) -> tuple[bool, list[str]]:
    """校验 7：各工具仓 `tests/_cleanup.py` 跨仓逐字节一致。"""
    hashes: dict[str, list[str]] = {}
    for tool in tools:
        p = tool / "tests" / "_cleanup.py"
        if p.is_file():
            digest = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
            hashes.setdefault(digest, []).append(tool.name)
    if len(hashes) > 1:
        lines = ["[FAIL] [cleanup-wrapper-parity]: tests/_cleanup.py 跨仓不一致："]
        for digest, names in hashes.items():
            lines.append(f"         sha256:{digest}  {', '.join(names)}")
        return False, lines
    if hashes:
        digest, names = next(iter(hashes.items()))
        return True, [f"[ok] tests/_cleanup.py {len(names)} 份一致（sha256:{digest}）"]
    return True, []


def run_repo_gate(tool_paths: list[Path]) -> tuple[bool, list[str]]:
    """对给定工具仓列表执行全部 7 项只读校验，返回 `(all_ok, output_lines)`。"""
    all_ok = True
    output: list[str] = []
    for tool in tool_paths:
        tool_ok = True
        tool_msgs: list[str] = []
        for fn in (
            check_ci_tests_coverage,
            check_git_hygiene,
            check_version_docs_sync,
            check_locales_consistency,
            check_bat_hygiene_and_safety,
            check_workflow_cli_parity,
        ):
            ok, msgs = fn(tool)
            tool_ok = tool_ok and ok
            tool_msgs.extend(msgs)
        if tool_ok:
            output.append(f"[ok] {tool.name}: 全部仓级校验通过")
        output.extend(tool_msgs)
        all_ok = all_ok and tool_ok

    parity_ok, parity_msgs = check_cleanup_wrapper_parity(tool_paths)
    output.extend(parity_msgs)
    all_ok = all_ok and parity_ok
    return all_ok, output


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="工具仓工程合规轻量只读校验脚本")
    ap.add_argument("--roots", nargs="*", default=None,
                    help="要检查的工具仓目录名（默认：与模板仓同级且含 src/template 的目录）")
    ap.add_argument("--parent", default=str(PARENT),
                    help="工具仓父目录路径（默认：模板仓上级目录）")
    args = ap.parse_args(argv)
    parent = Path(args.parent)
    names = args.roots if args.roots is not None else default_roots(parent=parent)
    tool_paths = [parent / name for name in names if (parent / name).is_dir()]
    if not tool_paths:
        print("[skip] 未找到可校验的工具仓目录")
        return 0
    ok, lines = run_repo_gate(tool_paths)
    for ln in lines:
        print(ln)
    print(f"\n结果：{'通过（exit 0）' if ok else '存在失败项（exit 1）'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
