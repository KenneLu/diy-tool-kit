# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: preflight | TEMPLATE-VER: 1.1.1
"""preflight｜发版与改版本号前的本地同源预检脚本（防本地绿、远端 CI 红、反复烧 Tag）。

推荐在「改版本号 +0.0.1 与打推 Tag 之前」先跑通本预检（开发期保持旧版本号、改动挂 `CHANGELOG.md` 的
`## Unreleased`），确保修改与推送两步不可逆动作前已验完构建、打包与模拟升级。

串行执行以下门禁（任一失败返回非 0，绝不静默放行）：
  1. Git 工作树卫生（含未追踪文件拦截；开发期自测可传 `--allow-dirty`）；
  2. 公共模板子模块 `src/template` 远端可达校验（确保 gitlink 提交已先推至模板远端）；
  3. 模板借条与仓级工程合规检查（`sync_check.py` + `repo_gate.py`）；
  4. 英文区域构建校验（注入 `LANG=en_US.UTF-8`、`LC_ALL=en_US.UTF-8`、`PYTHONUTF8=1` 跑 `build.bat`）；
  5. 单源打包 + OTA 布局 + PE 版本 + SHA-256 门禁（`package_release.py`）；
  6. 第一档全自动无头真包本地 OTA 预演（`run_local_ota_rehearsal.py`）；
  7. 可选远端门禁（`--check-remote-ci`）：校验 `HEAD == @{u}`、远端无同名 Tag（`--pre-bump` 模式跳过
     旧版本号 Tag 查重）、且当前 `HEAD` 的远端 CI 已全绿。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_HERE = Path(__file__).resolve()
_TPL_ROOT = _HERE.parents[1]
if str(_TPL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TPL_ROOT))

from build_release import package_release as _pkg  # noqa: E402
from ota_test import run_local_ota_rehearsal as _rehearsal  # noqa: E402


def _run_git(repo: Path, *args: str, timeout: int = 30) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def check_clean_worktree(tool_dir: Path) -> tuple[bool, str]:
    rc, out, err = _run_git(tool_dir, "status", "--porcelain")
    if rc != 0:
        return False, f"git status failed: {err or out}"
    if out:
        sample = "; ".join(out.splitlines()[:5])
        return False, f"working tree is dirty or has untracked files: {sample}"
    return True, "clean"


def check_submodule_pushed(tool_dir: Path, submodule_rel: str = "src/template", *, fetch: bool = True) -> tuple[bool, str]:
    """验证 `src/template` gitlink 指向的提交已推送到模板远端分支，防止远端 CI 检出子模块失败。"""
    rc, line, _ = _run_git(tool_dir, "ls-tree", "HEAD", submodule_rel)
    if rc != 0 or not line.startswith("160000 commit"):
        return True, "no git submodule at src/template (skipped)"
    sha = line.split()[2]
    sub_dir = tool_dir / submodule_rel
    if not sub_dir.exists():
        return False, f"submodule {submodule_rel} not initialized"
    rc_b, branches, err_b = _run_git(sub_dir, "branch", "-r", "--contains", sha)
    if rc_b == 0 and branches.strip():
        first_ref = branches.splitlines()[0].strip()
        return True, f"submodule {sha[:8]} reachable on {first_ref}"
    # 本地远端跟踪分支未命中时主动 fetch 一次再复查，避免远端已推进但本地未拉导致假红
    if fetch:
        _run_git(sub_dir, "fetch", "--quiet", "origin", timeout=30)
        rc_b, branches, err_b = _run_git(sub_dir, "branch", "-r", "--contains", sha)
        if rc_b == 0 and branches.strip():
            first_ref = branches.splitlines()[0].strip()
            return True, f"submodule {sha[:8]} reachable on {first_ref}"
    # 回退检查远端 ls-remote 精确命中（例如仅推了 tag）
    rc_ls, refs_out, _ = _run_git(sub_dir, "ls-remote", "origin")
    if rc_ls == 0 and sha in refs_out:
        return True, f"submodule {sha[:8]} reachable via remote ref"
    return False, (
        f"submodule {submodule_rel} commit {sha[:8]} is NOT on origin remote "
        f"(push my-diy-tool-template first! {err_b})"
    )


def check_remote_tag_absent(tool_dir: Path, tag: str) -> tuple[bool, str]:
    rc, out, err = _run_git(tool_dir, "ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if rc != 0:
        return False, f"git ls-remote failed: {err or out}"
    if out.strip():
        return False, f"remote tag {tag} already exists on origin (refusing to overwrite published tag)"
    return True, f"remote tag {tag} is free"


def check_head_pushed(tool_dir: Path) -> tuple[bool, str]:
    rc_l, local_sha, err_l = _run_git(tool_dir, "rev-parse", "HEAD")
    rc_r, remote_sha, err_r = _run_git(tool_dir, "rev-parse", "@{u}")
    if rc_l != 0 or rc_r != 0:
        return False, f"cannot compare HEAD vs upstream: {err_l or err_r}"
    if local_sha != remote_sha:
        return False, f"HEAD ({local_sha[:8]}) != upstream ({remote_sha[:8]}); push main first"
    return True, f"HEAD {local_sha[:8]} synced with upstream"


def evaluate_gh_runs_for_commit(runs: list[dict], *, required_workflow: str = "tests") -> tuple[bool, str]:
    """纯函数判据：按 `workflowName` 聚合取最新一次运行（最大 `databaseId`），校验已绿且无失败项。"""
    if not runs:
        return False, "no remote GitHub Actions runs found for HEAD commit"
    latest_by_wf: dict[str, tuple[int, int, dict]] = {}
    for idx, r in enumerate(runs):
        wf_key = str(r.get("workflowName") or f"__unnamed_{idx}").strip().lower()
        try:
            run_id = int(r.get("databaseId") or 0)
        except (TypeError, ValueError):
            run_id = 0
        prev = latest_by_wf.get(wf_key)
        # databaseId 更大者较新；无 id 时保留后出现者
        if prev is None or (run_id > prev[0]) or (run_id == prev[0] and idx > prev[1]):
            latest_by_wf[wf_key] = (run_id, idx, r)
    latest_runs = [entry[2] for entry in latest_by_wf.values()]

    failed = [
        f"{r.get('workflowName')}({r.get('conclusion')})"
        for r in latest_runs
        if r.get("status") == "completed" and r.get("conclusion") not in ("success", "skipped")
    ]
    if failed:
        return False, f"remote CI latest run failed on HEAD: {', '.join(failed)}"
    pending = [
        f"{r.get('workflowName')}({r.get('status')})"
        for r in latest_runs
        if r.get("status") != "completed"
    ]
    if pending:
        return False, f"remote CI still in progress on HEAD: {', '.join(pending)}"
    req_ok = any(
        (not required_workflow or str(r.get("workflowName", "")).lower() == required_workflow.lower())
        and r.get("status") == "completed"
        and r.get("conclusion") == "success"
        for r in latest_runs
    )
    if not req_ok:
        return False, f"required workflow {required_workflow!r} has no completed success run on HEAD"
    return True, f"remote CI green ({len(latest_runs)} workflow(s) latest run passed)"


def check_remote_ci_green(tool_dir: Path, *, required_workflow: str = "tests") -> tuple[bool, str]:
    if not shutil.which("gh"):
        return False, "GitHub CLI (gh) not found on PATH (pass --skip-ci-check only for offline override)"
    rc_h, head_sha, err_h = _run_git(tool_dir, "rev-parse", "HEAD")
    if rc_h != 0:
        return False, f"git rev-parse HEAD failed: {err_h}"
    proc = subprocess.run(
        [
            "gh", "run", "list",
            "--commit", head_sha,
            "--json", "workflowName,status,conclusion,databaseId",
        ],
        cwd=str(tool_dir),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    if proc.returncode != 0:
        return False, f"gh run list failed: {(proc.stderr or proc.stdout).strip()}"
    try:
        runs = json.loads(proc.stdout or "[]")
    except ValueError as exc:
        return False, f"invalid gh JSON output: {exc}"
    return evaluate_gh_runs_for_commit(runs, required_workflow=required_workflow)


def _find_template_script(tool_dir: Path, filename: str) -> Path | None:
    for cand in (
        tool_dir.parent / "my-diy-tool-template" / filename,
        tool_dir / "src" / "template" / filename,
        _TPL_ROOT / filename,
    ):
        if cand.is_file():
            return cand
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-release local CI-parity preflight gate")
    ap.add_argument("--tool-dir", default=".", help="Tool repository root")
    ap.add_argument("--layout", choices=("nested", "flat"), default="nested", help="Release zip layout")
    ap.add_argument("--forbid-glob", action="append", default=[], help="Forbidden deliverable glob pattern")
    ap.add_argument("--build-arg", action="append", default=[], help="Extra arg(s) passed to build.bat before norun nopause (e.g. release)")
    ap.add_argument("--no-pe-check", action="store_true", help="Skip Win32 PE FileVersion check in package_release")
    ap.add_argument("--smoke-arg", action="append", default=[], help="Smoke args for Tier-1 laid-down exe")
    ap.add_argument("--smoke-config", default="", help="Optional config path pinned for Tier-1 --smoke")
    ap.add_argument("--smoke-env", action="append", default=[], help="Extra KEY=VAL env override(s) for Tier-1 --smoke")
    ap.add_argument("--no-smoke", action="store_true", help="Skip laid-down exe --smoke during Tier-1 rehearsal")
    ap.add_argument("--allow-dirty", action="store_true", help="Allow dirty worktree (for mid-dev local checks)")
    ap.add_argument("--skip-build", action="store_true", help="Skip build.bat (reuse existing release/<pkg>/)")
    ap.add_argument("--skip-rehearsal", action="store_true", help="Skip Tier-1 local OTA rehearsal")
    ap.add_argument("--skip-submodule-remote", action="store_true", help="Skip remote submodule reachability check")
    ap.add_argument("--check-remote-ci", action="store_true", help="Verify HEAD pushed, remote tag absent, and remote CI green")
    ap.add_argument("--pre-bump", action="store_true", help="Pre-version-bump mode: with --check-remote-ci, skip remote-tag-absent check for the current (old) VERSION")
    ap.add_argument("--skip-ci-check", action="store_true", help="Explicitly bypass gh remote CI green check (with warning)")
    ap.add_argument("--required-workflow", default="tests", help="Workflow name required green when --check-remote-ci is set")
    args = ap.parse_args(argv)

    tool_dir = Path(args.tool_dir).resolve()
    params = _rehearsal.read_tool_params(tool_dir)
    app_id = params["APP_ID"] or tool_dir.name
    exe_name = params["EXE_NAME"] or f"{app_id}.exe"
    version = params["VERSION"]
    repo = f"{params['REPO_OWNER']}/{params['REPO_NAME'] or app_id}"
    preserve_dirs = tuple(params["UPDATE_PRESERVE_DIRS"] or ())

    if not version:
        print("[FAIL] Cannot read VERSION from src/app_params.py or src/main.py", file=sys.stderr)
        return 2

    failures: list[str] = []

    def step(name: str, ok: bool, detail: str = "") -> None:
        tag = "[PASS]" if ok else "[FAIL]"
        print(f"{tag} {name}" + (f": {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(name)

    # 1. Clean worktree
    if args.allow_dirty:
        print("[SKIP] clean-worktree (--allow-dirty)", flush=True)
    else:
        ok, msg = check_clean_worktree(tool_dir)
        step("clean-worktree", ok, msg)

    # 2. Submodule remote reachability
    if args.skip_submodule_remote:
        print("[SKIP] submodule-remote (--skip-submodule-remote)", flush=True)
    else:
        ok, msg = check_submodule_pushed(tool_dir)
        step("submodule-remote", ok, msg)

    # 3. sync_check + repo_gate
    for script_name in ("sync_check.py", "repo_gate.py"):
        sp = _find_template_script(tool_dir, script_name)
        if sp is None:
            print(f"[SKIP] {script_name} not found", flush=True)
            continue
        cmd = [sys.executable, str(sp), "--roots", tool_dir.name]
        if script_name == "repo_gate.py":
            cmd.extend(["--parent", str(tool_dir.parent)])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        detail = (proc.stdout or proc.stderr or "").strip().splitlines()[-1:] or [""]
        step(script_name, proc.returncode == 0, detail[0])

    # 4. English-locale build.bat
    build_ok = True
    if not args.skip_build:
        build_bat = tool_dir / "build.bat"
        if not build_bat.is_file():
            build_bat = tool_dir / "scripts" / "build.bat"
        if build_bat.is_file():
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["LANG"] = "en_US.UTF-8"
            env["LC_ALL"] = "en_US.UTF-8"
            env["DIY_TOOL_NO_DIALOG"] = "1"
            build_args = [*(args.build_arg or ()), "norun", "nopause"]
            print(f"[RUN ] {build_bat.name} {' '.join(build_args)} (en_US.UTF-8 parity) ...", flush=True)
            proc = subprocess.run(
                [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"),
                 "/c", str(build_bat), *build_args],
                cwd=str(tool_dir),
                env=env,
            )
            build_ok = proc.returncode == 0
            step("en-US build.bat", build_ok, f"rc={proc.returncode}")
        else:
            build_ok = False
            step("en-US build.bat", False, "build.bat not found")

    # 5. Single-source package + layout + PE + sha256
    src_dir = tool_dir / "release" / f"{app_id}-{version}"
    out_zip = tool_dir / "release" / f"{app_id}-{version}-windows-x64.zip"
    pkg_ok = False
    if build_ok or args.skip_build:
        try:
            info = _pkg.package_release(
                src_dir, out_zip, app_id, version,
                layout=args.layout, exe_name=exe_name, forbid_globs=args.forbid_glob,
                verify_pe=not args.no_pe_check,
            )
            pkg_ok = True
            step(
                "package_release",
                True,
                f"{out_zip.name} ({info['file_count']} files, pe={info['file_version'] or 'n/a'})",
            )
        except Exception as exc:
            step("package_release", False, str(exc))

    # 6. Tier-1 real-zip local OTA rehearsal
    smoke_env_extra: dict[str, str] = {}
    for pair in args.smoke_env or ():
        if "=" in pair:
            k, v = pair.split("=", 1)
            smoke_env_extra[k.strip()] = v
    if not args.skip_rehearsal and pkg_ok:
        smoke_args = None if args.no_smoke else (args.smoke_arg or ["--smoke"])
        ok, sub_fails = _rehearsal.run_tier1_automated(
            zip_path=out_zip,
            app_id=app_id,
            exe_name=exe_name,
            repo=repo,
            version=version,
            preserve_dirs=preserve_dirs,
            smoke_args=smoke_args,
            smoke_config=Path(args.smoke_config) if args.smoke_config else None,
            smoke_env_extra=smoke_env_extra or None,
            verify_pe=not args.no_pe_check,
            tool_dir=tool_dir,
        )
        step("tier1-ota-rehearsal", ok, "ok" if ok else f"failed: {', '.join(sub_fails)}")

    # 7. Remote pre-tag gate
    if args.check_remote_ci:
        ok_p, msg_p = check_head_pushed(tool_dir)
        step("head-pushed", ok_p, msg_p)
        if args.pre_bump:
            print(f"[SKIP] remote-tag-absent (v{version} skipped in --pre-bump mode)", flush=True)
        else:
            ok_t, msg_t = check_remote_tag_absent(tool_dir, f"v{version}")
            step("remote-tag-absent", ok_t, msg_t)
        if args.skip_ci_check:
            print("[WARN] remote CI green check bypassed via --skip-ci-check", flush=True)
        else:
            ok_c, msg_c = check_remote_ci_green(tool_dir, required_workflow=args.required_workflow)
            step("remote-ci-green", ok_c, msg_c)

    print("\nPREFLIGHT " + ("ALL PASS" if not failures else f"FAILED ({len(failures)}): {', '.join(failures)}"), flush=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
