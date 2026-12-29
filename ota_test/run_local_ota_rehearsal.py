# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: ota_rehearsal | TEMPLATE-VER: 1.0.2
r"""run_local_ota_rehearsal｜本地免推送、免烧 Tag 的两档真实候选包 OTA 预演工具。

提供两种模式（共享本地纯数字回环 `127.0.0.1:<port>` Mock GitHub Releases 服务）：

  1. **第一档 · 全自动无头真包预演（默认，适合本地 preflight 与 CI）**：
     * 自动读取工具 `src/app_params.py`（`APP_ID` / `EXE_NAME` / `VERSION` / `UPDATE_PRESERVE_DIRS`）；
     * 在隔离 `%TEMP%\<APP_ID>\ota-rehearsal-*` 沙盒内预埋旧废文件、保留目录大模型哨兵；
     * 启动本地 `127.0.0.1` HTTP 服务托管刚打出的真实候选 `.zip` + `.sha256`；
     * 走真实 `update_helper.check_update` → `download_and_prepare`（真实流式 HTTP、SHA-256、Zip Slip、
       `resolve_staged_dir`、生成带 `/XD` 保护的 `apply.bat`）→ 实跑 `robocopy` 快照/铺设/`/XD`/回滚验证
       → 对落盘真实 `.exe` 做 PE `FileVersion` 核验与双隔离环境变量 `--smoke` 验活 → 清空沙盒；
     * 不强杀也不冲突桌面正在运行的正式实例，不留孤儿托盘进程，不碰真实 `%LOCALAPPDATA%`。

  2. **第二档 · 人工肉眼交互预演（`--interactive`，支持 `--slow-kbps` 温和限速）**：
     * 启动本地回环 Mock 服务挂出新包（支持 `--serve-version 9.9.9` 在不改源码版本号前直接触发旧版检测到更新）；
     * 检测桌面是否正运行同名正式进程并清晰提示先退出（生产 `apply.bat` 按 `imagename` 等旧进程退出）；
     * 在隔离沙盒复制旧版安装目录（跳过保留目录大体积资产、自动预埋轻量哨兵文件），以隔离
       `<APP_UC>_DATA_DIR` / `<APP_UC>_CONFIG` / `<APP_UC>_UPDATE_BASE_URL` 拉起沙盒旧版真实 `.exe`；
     * 人工亲手点「检查更新 → 看进度条 → 立即更新 → 真退真启」，完成后回车自动 `--quit` 验哨兵并清场。
"""
from __future__ import annotations

import argparse
import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
import temp_kit  # noqa: E402
from temp_kit import temp_kit as _tk_mod  # noqa: E402
from update_helper import update_helper as _uh  # noqa: E402


def _ast_read_top_constants(py_file: Path, names: set[str]) -> dict[str, object]:
    found: dict[str, object] = {}
    if not py_file.is_file():
        return found
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
    except SyntaxError:
        return found
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in names:
                try:
                    found[name] = ast.literal_eval(node.value)
                except Exception:
                    continue
    return found


def read_tool_params(tool_dir: Path) -> dict:
    """用 AST 只读解析工具 `src/app_params.py`（`VERSION` 缺省时回退只读解析 `src/main.py`），不执行工具业务代码。"""
    params_file = tool_dir / "src" / "app_params.py"
    out = {
        "APP_ID": "",
        "APP_NAME": "",
        "EXE_NAME": "",
        "REPO_OWNER": "example",
        "REPO_NAME": "",
        "VERSION": "",
        "UPDATE_PRESERVE_DIRS": (),
    }
    out.update(_ast_read_top_constants(params_file, set(out)))
    if not out["VERSION"]:
        main_vals = _ast_read_top_constants(tool_dir / "src" / "main.py", {"VERSION"})
        if isinstance(main_vals.get("VERSION"), str):
            out["VERSION"] = main_vals["VERSION"]
    if not out["EXE_NAME"] and out["APP_ID"]:
        out["EXE_NAME"] = f"{out['APP_ID']}.exe"
    if not out["REPO_NAME"] and out["APP_ID"]:
        out["REPO_NAME"] = out["APP_ID"]
    if out["UPDATE_PRESERVE_DIRS"]:
        out["UPDATE_PRESERVE_DIRS"] = tuple(out["UPDATE_PRESERVE_DIRS"])
    else:
        out["UPDATE_PRESERVE_DIRS"] = ()
    return out


def is_process_running(exe_name: str) -> bool:
    """检查当前系统是否正在运行指定镜像名的进程（全路径 tasklist.exe）。"""
    if os.name != "nt" or not exe_name:
        return False
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    tasklist = os.path.join(sys_root, "System32", "tasklist.exe")
    try:
        res = subprocess.run(
            [tasklist, "/fi", f"imagename eq {exe_name}", "/nh"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=10,
        )
        return exe_name.lower() in (res.stdout or "").lower()
    except Exception:
        return False


class LocalReleaseServer:
    """绑定在 `127.0.0.1:<ephemeral>` 的本地 Mock GitHub Releases HTTP 服务。"""

    def __init__(
        self,
        *,
        repo: str,
        app_id: str,
        serve_version: str,
        zip_path: Path,
        sha256_path: Path | None = None,
        slow_kbps: int = 0,
    ):
        self.repo = repo
        self.app_id = app_id
        self.serve_version = serve_version
        self.zip_path = Path(zip_path).resolve()
        self.sha256_path = (
            Path(sha256_path).resolve()
            if sha256_path is not None
            else Path(str(self.zip_path) + ".sha256")
        )
        self.slow_kbps = max(0, int(slow_kbps or 0))
        self.requests_seen: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""

    def _sha256_bytes(self) -> bytes:
        if self.sha256_path.is_file():
            return self.sha256_path.read_bytes()
        digest = _pkg._sha256_file(self.zip_path).upper()
        stem = f"{self.app_id}-{self.serve_version}-windows-x64.zip"
        return f"{digest}  {stem}\n".encode("utf-8")

    def start(self) -> str:
        parent = self
        stem = f"{self.app_id}-{self.serve_version}-windows-x64"
        latest_path = f"/repos/{self.repo}/releases/latest"
        zip_route = f"/{self.repo}/releases/download/v{self.serve_version}/{stem}.zip"
        sha_route = f"/{self.repo}/releases/download/v{self.serve_version}/{stem}.zip.sha256"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):  # noqa: N802
                req_path = self.path.split("?", 1)[0]
                parent.requests_seen.append(req_path)
                if req_path == latest_path:
                    payload = json.dumps(
                        {"tag_name": f"v{parent.serve_version}", "name": f"{parent.app_id}-{parent.serve_version}"}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if req_path == sha_route:
                    payload = parent._sha256_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if req_path == zip_route:
                    total = parent.zip_path.stat().st_size
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(total))
                    self.end_headers()
                    chunk_sz = 65536
                    bytes_per_sec = parent.slow_kbps * 1024 if parent.slow_kbps > 0 else 0
                    with open(parent.zip_path, "rb") as fh:
                        while True:
                            t0 = time.monotonic()
                            buf = fh.read(chunk_sz)
                            if not buf:
                                break
                            try:
                                self.wfile.write(buf)
                                self.wfile.flush()
                            except OSError:
                                break
                            if bytes_per_sec > 0:
                                expect_dt = len(buf) / bytes_per_sec
                                rem = expect_dt - (time.monotonic() - t0)
                                if rem > 0:
                                    time.sleep(rem)
                    return

                self.send_response(404)
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="ota-local-mock-http",
            daemon=True,
        )
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None


def _plant_preserve_sentinels(install_dir: Path, preserve_dirs: tuple[str, ...]) -> dict[Path, str]:
    sentinels: dict[Path, str] = {}
    for pdir in preserve_dirs:
        p1 = install_dir / pdir / "sentinel_keep.bin"
        p2 = install_dir / pdir / "nested" / "weights.bin"
        p1.parent.mkdir(parents=True, exist_ok=True)
        p2.parent.mkdir(parents=True, exist_ok=True)
        v1 = f"PRESERVE_SENTINEL_{pdir}_ROOT"
        v2 = f"PRESERVE_SENTINEL_{pdir}_NESTED"
        p1.write_text(v1, encoding="utf-8")
        p2.write_text(v2, encoding="utf-8")
        sentinels[p1] = v1
        sentinels[p2] = v2
    return sentinels


def _run_robocopy(src: Path, dst: Path, *, purge: bool, exclude_dirs: list[Path]) -> int:
    sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
    robocopy = os.path.join(sys_root, "System32", "Robocopy.exe")
    cmd = [robocopy, str(src), str(dst), "/e"]
    if purge:
        cmd.append("/purge")
    if exclude_dirs:
        cmd.append("/XD")
        cmd.extend(str(p) for p in exclude_dirs)
    cmd.extend(["/njh", "/njs", "/nfl", "/ndl", "/R:2", "/W:1"])
    res = subprocess.run(
        cmd, capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=120,
    )
    return res.returncode


def run_tier1_automated(
    *,
    zip_path: Path,
    app_id: str,
    exe_name: str,
    repo: str,
    version: str,
    preserve_dirs: tuple[str, ...],
    smoke_args: list[str] | None = None,
    smoke_config: Path | None = None,
    smoke_env_extra: dict[str, str] | None = None,
    verify_pe: bool = True,
    tool_dir: Path | None = None,
) -> tuple[bool, list[str]]:
    """第一档：全自动无头真包本地 OTA 预演（零网络、零弹窗、零桌面冲突、零残留）。"""
    logs: list[str] = []
    fails: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        line = f"  {'ok  ' if ok else 'FAIL'} {label}" + (f"  {detail}" if detail else "")
        logs.append(line)
        print(line, flush=True)
        if not ok:
            fails.append(label)

    server = LocalReleaseServer(
        repo=repo, app_id=app_id, serve_version=version, zip_path=zip_path,
    )
    old_app_id = _uh.APP_ID
    old_exe_name = _uh.EXE_NAME
    old_repo = _uh.REPO
    old_preserve = _uh.UPDATE_PRESERVE_DIRS
    old_tempfile = _uh.tempfile
    old_tk_app_id = _tk_mod.APP_ID
    _tk_mod.APP_ID = app_id
    sandbox = temp_kit.scratch_dir("ota-rehearsal")
    try:
        base_url = server.start()
        _uh.APP_ID = app_id
        _uh.EXE_NAME = exe_name
        _uh.REPO = repo
        _uh.UPDATE_PRESERVE_DIRS = preserve_dirs

        # 1) 真实回环 check_update
        chk = _uh.check_update("0.0.1", force=True, repo=repo, base_url=base_url)
        check(
            "loopback check_update detects candidate version",
            (not chk.get("error")) and chk.get("newer") is True and chk.get("latest") == version,
            str(chk),
        )

        # 2) 准备沙盒安装目录（含旧文件与 preserve_dirs 哨兵）
        data_dir = sandbox / "data"
        install_dir = data_dir / "install"
        staging_dir = data_dir / "update-staging"
        backup_dir = data_dir / "_backup"
        snapshot_dir = data_dir / "_backup.pre"
        bat_tmp = sandbox / "bat-tmp"
        install_dir.mkdir(parents=True)
        bat_tmp.mkdir(parents=True)
        (install_dir / exe_name).write_bytes(b"OLD_EXE_STUB")
        (install_dir / "stale_old_file.txt").write_text("stale", encoding="utf-8")
        sentinels = _plant_preserve_sentinels(install_dir, preserve_dirs)

        # 3) 走真实 download_and_prepare（真实 HTTP 下载、SHA-256、Zip Slip、resolve_staged_dir、apply.bat 生成）
        progress_seen: list[tuple[int, int]] = []
        _uh.tempfile = type("_TmpShim", (), {"gettempdir": staticmethod(lambda: str(bat_tmp))})
        script_str = _uh.download_and_prepare(
            version,
            str(install_dir),
            str(staging_dir),
            log=lambda *a: None,
            backup_dir=str(backup_dir),
            snapshot_dir=str(snapshot_dir),
            repo=repo,
            exe_name=exe_name,
            progress=lambda d, t: progress_seen.append((d, t)),
            preserve_dirs=preserve_dirs,
            base_url=base_url,
        )
        script_path = Path(script_str)
        script_text = script_path.read_text(encoding="utf-8", errors="replace")
        check("real loopback download delivered progress", bool(progress_seen) and progress_seen[-1][0] > 0)
        check("apply.bat generated outside staging", script_path.is_file() and script_path.parent == bat_tmp)

        if preserve_dirs:
            xd_ok = True
            for pdir in preserve_dirs:
                if (
                    "/XD" not in script_text
                    or f'"%TARGET%\\{pdir}"' not in script_text
                    or f'"%STAGE%\\{pdir}"' not in script_text
                    or f'"%SNAPSHOT%\\{pdir}"' not in script_text
                ):
                    xd_ok = False
            check(
                "apply.bat /XD protects all UPDATE_PRESERVE_DIRS",
                xd_ok,
                f"preserve_dirs={preserve_dirs}",
            )
        else:
            check(
                "apply.bat omits /XD when UPDATE_PRESERVE_DIRS is empty",
                "/XD" not in script_text,
            )

        # 4) 在隔离沙盒按 apply.bat 同款三段 robocopy 铺设真实候选包（绝不启动孤儿 GUI 托盘，也不撞桌面活实例）
        staged_pkg = _uh.resolve_staged_dir(staging_dir / "package", exe_name=exe_name)
        if os.name == "nt":
            rc_snap = _run_robocopy(
                install_dir, snapshot_dir, purge=False,
                exclude_dirs=[install_dir / d for d in preserve_dirs],
            )
            check("snapshot robocopy succeeded (rc < 8)", rc_snap < 8, f"rc={rc_snap}")
            rc_copy = _run_robocopy(
                staged_pkg, install_dir, purge=True,
                exclude_dirs=[p for d in preserve_dirs for p in (install_dir / d, staged_pkg / d)],
            )
            check("install /e /purge /XD robocopy succeeded (rc < 8)", rc_copy < 8, f"rc={rc_copy}")
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            shutil.move(str(snapshot_dir), str(backup_dir))
            shutil.rmtree(staging_dir)
        else:
            check("non-Windows rehearsal skipped robocopy", True)

        # 5) 核验保留目录完好、旧文件清零且进 _backup、未误拷贝保留目录进 _backup
        sentinels_ok = all(p.is_file() and p.read_text(encoding="utf-8") == val for p, val in sentinels.items())
        check("all preserve_dirs sentinels survived intact", sentinels_ok, f"count={len(sentinels)}")
        backup_clean = all(not (backup_dir / d).exists() for d in preserve_dirs)
        check("preserve_dirs excluded from _backup snapshot", backup_clean)
        check("stale_old_file purged & rotated to _backup",
              (not (install_dir / "stale_old_file.txt").exists()) and (backup_dir / "stale_old_file.txt").is_file())
        new_exe = install_dir / exe_name
        check("new real executable laid down", new_exe.is_file())

        # 6) PE 版本核验
        if verify_pe and os.name == "nt":
            pe = _pkg.read_pe_version(new_exe)
            check(
                "laid-down exe PE FileVersion matches expected VERSION",
                _pkg.version_matches_pe(version, pe["file_version"]),
                f"actual={pe['file_version']!r} expected={version!r}",
            )

        # 7) 冻结态隔离 --smoke 验活（双环境变量隔离 + 清除宿主 *_CONFIG 泄漏 + DIY_TOOL_NO_DIALOG=1）
        if smoke_args:
            app_uc = app_id.upper().replace("-", "_")
            smoke_env = os.environ.copy()
            smoke_env["PYTHONUTF8"] = "1"
            smoke_env["DIY_TOOL_NO_DIALOG"] = "1"
            smoke_env[f"{app_uc}_DATA_DIR"] = str(sandbox / "smoke-data")
            smoke_env.pop(f"{app_uc}_CONFIG", None)
            if smoke_config is not None:
                smoke_env[f"{app_uc}_CONFIG"] = str(Path(smoke_config).resolve())
            else:
                cfg_candidate = install_dir / "config.json"
                if cfg_candidate.is_file():
                    smoke_env[f"{app_uc}_CONFIG"] = str(cfg_candidate)
            for k, v in (smoke_env_extra or {}).items():
                smoke_env[str(k)] = str(v)
            run_cwd = str(tool_dir) if (tool_dir and tool_dir.is_dir()) else str(install_dir)
            res_smoke = subprocess.run(
                [str(new_exe), *smoke_args],
                cwd=run_cwd,
                env=smoke_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            smoke_log = install_dir / "smoke.log"
            smoke_out = (res_smoke.stdout or "") + (res_smoke.stderr or "")
            if smoke_log.is_file():
                smoke_out += "\n" + smoke_log.read_text(encoding="utf-8", errors="replace")
            check(
                f"laid-down real exe {' '.join(smoke_args)} passed",
                res_smoke.returncode == 0,
                f"rc={res_smoke.returncode} {smoke_out.strip()[:160]}",
            )
    finally:
        server.stop()
        _uh.APP_ID = old_app_id
        _uh.EXE_NAME = old_exe_name
        _uh.REPO = old_repo
        _uh.UPDATE_PRESERVE_DIRS = old_preserve
        _uh.tempfile = old_tempfile
        _uh._PUBLISHED["ready"] = None
        _uh._PUBLISHED["pending_cmd"] = None
        temp_kit.rmtree_cleanup(sandbox)
        _tk_mod.APP_ID = old_tk_app_id

    return (not fails), fails


def run_tier2_interactive(
    *,
    zip_path: Path,
    old_dir: Path,
    app_id: str,
    exe_name: str,
    repo: str,
    serve_version: str,
    preserve_dirs: tuple[str, ...],
    slow_kbps: int = 4096,
    force_launch: bool = False,
) -> int:
    """第二档：人工肉眼交互式本地 OTA 预演（真实弹窗、真实退出与替换重启、沙盒零污染）。"""
    if not old_dir.is_dir() or not (old_dir / exe_name).is_file():
        print(f"[ERROR] --old-dir must contain {exe_name}: {old_dir}", file=sys.stderr)
        return 2

    if is_process_running(exe_name) and not force_launch:
        print(
            f"[BLOCKED] Detected running {exe_name} on this machine.\n"
            f"  Production apply.bat waits for all '{exe_name}' processes to exit before replacing files.\n"
            f"  Please exit the live tray app first, then re-run this command.\n"
            f"  (Your real install dir and %LOCALAPPDATA% will NOT be modified by this sandbox.)",
            file=sys.stderr,
        )
        return 3

    old_tk_app_id = _tk_mod.APP_ID
    _tk_mod.APP_ID = app_id
    sandbox = temp_kit.scratch_dir("ota-interactive")
    install_dir = sandbox / "install"
    data_root = sandbox / "data"
    # paths.py 契约：USER_DATA_DIR = Path(<APP_UC>_DATA_DIR) / APP_ID
    app_data_dir = data_root / app_id
    app_data_dir.mkdir(parents=True)

    # 复制旧版安装目录到沙盒，刻意跳过大体积 preserve_dirs 并改埋轻量哨兵文件
    skip_low = {d.lower() for d in preserve_dirs}
    install_dir.mkdir(parents=True)
    for child in old_dir.iterdir():
        if child.is_dir() and child.name.lower() in skip_low:
            continue
        dst = install_dir / child.name
        if child.is_dir():
            shutil.copytree(child, dst)
        else:
            shutil.copy2(child, dst)
    sentinels = _plant_preserve_sentinels(install_dir, preserve_dirs)

    server = LocalReleaseServer(
        repo=repo, app_id=app_id, serve_version=serve_version,
        zip_path=zip_path, slow_kbps=slow_kbps,
    )
    app_uc = app_id.upper().replace("-", "_")
    try:
        base_url = server.start()
        env = os.environ.copy()
        env[f"{app_uc}_DATA_DIR"] = str(data_root)
        env[f"{app_uc}_UPDATE_BASE_URL"] = base_url
        env["PYTHONUTF8"] = "1"
        env.pop(f"{app_uc}_CONFIG", None)
        cfg_src = install_dir / "config.json"
        if cfg_src.is_file():
            shutil.copy2(cfg_src, app_data_dir / "config.json")
            env[f"{app_uc}_CONFIG"] = str(app_data_dir / "config.json")

        print("=" * 72)
        print(f"[OTA INTERACTIVE REHEARSAL] {app_id} -> v{serve_version}")
        print(f"  Local loopback feed : {base_url} (slow_kbps={slow_kbps})")
        print(f"  Sandbox install dir : {install_dir}")
        print(f"  Sandbox data root   : {data_root}  (USER_DATA_DIR={app_data_dir})")
        print(f"  Preserve sentinels  : {preserve_dirs}")
        print("  Prerequisite        : --old-dir build must bundle template update_helper >= 1.8.0")
        print("=" * 72)
        print("Steps to verify:")
        print("  1. Right-click the tray icon -> click '检查更新 / Check for updates'")
        print(f"  2. Confirm v{serve_version} is detected, then click '立即更新 / Update now'")
        print("  3. Observe the progress dialog -> click '立即更新 / Apply now' -> watch clean restart")
        print("  4. Press ENTER here when done to stop the sandbox app, verify sentinels, and clean up.")
        print("=" * 72, flush=True)

        proc = subprocess.Popen([str(install_dir / exe_name)], cwd=str(install_dir), env=env)
        time.sleep(0.5)
        if proc.poll() is not None and proc.returncode != 0:
            print(f"[WARN] Sandbox process exited early with code {proc.returncode}.", file=sys.stderr)
        try:
            input("Press ENTER after verifying the upgraded sandbox app... ")
        except EOFError:
            pass

        # 优雅请求沙盒实例退出（写入 USER_DATA_DIR / quit.request）
        quit_req = app_data_dir / "quit.request"
        quit_req.write_text("ota-rehearsal-done\n", encoding="utf-8")
        deadline = time.time() + 10.0
        while time.time() < deadline and is_process_running(exe_name):
            time.sleep(0.3)
        if is_process_running(exe_name):
            print(
                f"[WARN] {exe_name} is still running after 10s (this tool may not watch quit.request). "
                "Please exit it from the tray menu, then press ENTER to finish cleanup.",
                file=sys.stderr,
                flush=True,
            )
            try:
                input("Press ENTER after exiting the sandbox tray icon... ")
            except EOFError:
                pass

        if not server.requests_seen:
            print(
                "[WARN] Local loopback server received 0 requests! "
                "Check whether --old-dir bundles update_helper >= 1.8.0 (older builds ignore _UPDATE_BASE_URL).",
                file=sys.stderr,
            )
        sentinels_ok = all(p.is_file() and p.read_text(encoding="utf-8") == val for p, val in sentinels.items())
        upd_log = app_data_dir / "update.log"
        log_ok = upd_log.is_file() and "done" in upd_log.read_text(encoding="utf-8", errors="replace")
        print(f"[RESULT] loopback HTTP requests seen    : {len(server.requests_seen)}")
        print(f"[RESULT] preserve_dirs sentinels intact : {sentinels_ok}")
        print(f"[RESULT] sandbox update.log has 'done'  : {log_ok}")
        if upd_log.is_file():
            print("--- update.log tail ---")
            print(upd_log.read_text(encoding="utf-8", errors="replace").strip()[-600:])
        return 0 if (sentinels_ok and log_ok) else 1
    finally:
        server.stop()
        temp_kit.rmtree_cleanup(sandbox)
        _tk_mod.APP_ID = old_tk_app_id


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Two-tier local loopback OTA rehearsal against a real locally-packaged candidate zip"
    )
    ap.add_argument("--tool-dir", default=".", help="Tool repository root (reads src/app_params.py)")
    ap.add_argument("--zip", required=True, help="Candidate release .zip file path")
    ap.add_argument("--version", default="", help="Expected candidate version (default: app_params.py VERSION)")
    ap.add_argument("--serve-version", default="", help="Version advertised by mock server in interactive mode")
    ap.add_argument("--app-id", default="", help="Override APP_ID")
    ap.add_argument("--exe-name", default="", help="Override EXE_NAME")
    ap.add_argument("--repo", default="", help="Override owner/repo")
    ap.add_argument("--smoke-arg", action="append", default=[], help="Smoke args for Tier-1 laid-down exe (e.g. --smoke-arg=--smoke)")
    ap.add_argument("--no-smoke", action="store_true", help="Explicitly skip laid-down exe --smoke in Tier-1 (same as omitting --smoke-arg)")
    ap.add_argument("--smoke-config", default="", help="Optional config path pinned via <APP_UC>_CONFIG for Tier-1 --smoke")
    ap.add_argument("--smoke-env", action="append", default=[], help="Extra KEY=VAL env override(s) for Tier-1 --smoke")
    ap.add_argument("--no-pe-check", action="store_true", help="Skip Win32 PE check in Tier-1")
    ap.add_argument("--interactive", action="store_true", help="Launch Tier-2 human interactive UI rehearsal")
    ap.add_argument("--old-dir", default="", help="Existing/older install directory cloned for Tier-2 interactive mode")
    ap.add_argument("--slow-kbps", type=int, default=4096, help="Throttle local HTTP download speed in KB/s for interactive mode")
    ap.add_argument("--force-launch", action="store_true", help="Bypass live-instance check in interactive mode")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    tool_dir = Path(args.tool_dir).resolve()
    params = read_tool_params(tool_dir)
    app_id = args.app_id or params["APP_ID"]
    exe_name = args.exe_name or params["EXE_NAME"] or (f"{app_id}.exe" if app_id else "")
    repo = args.repo or f"{params['REPO_OWNER']}/{params['REPO_NAME'] or app_id}"
    version = args.version or params["VERSION"]
    preserve_dirs = tuple(params["UPDATE_PRESERVE_DIRS"] or ())
    zip_path = Path(args.zip).resolve()

    if not app_id or not version or not zip_path.is_file():
        print("[ERROR] missing app_id, version, or valid --zip file", file=sys.stderr)
        return 2

    if args.interactive:
        old_dir = Path(args.old_dir).resolve() if args.old_dir else (tool_dir / "release" / f"{app_id}-{version}")
        serve_ver = args.serve_version or version
        return run_tier2_interactive(
            zip_path=zip_path,
            old_dir=old_dir,
            app_id=app_id,
            exe_name=exe_name,
            repo=repo,
            serve_version=serve_ver,
            preserve_dirs=preserve_dirs,
            slow_kbps=args.slow_kbps,
            force_launch=args.force_launch,
        )

    smoke_env_extra: dict[str, str] = {}
    for pair in args.smoke_env or ():
        if "=" not in pair:
            print(f"[ERROR] --smoke-env must be KEY=VAL, got {pair!r}", file=sys.stderr)
            return 2
        k, v = pair.split("=", 1)
        smoke_env_extra[k.strip()] = v

    print(f"[OTA REHEARSAL Tier-1] {app_id} v{version} zip={zip_path.name} preserve={preserve_dirs}", flush=True)
    ok, fails = run_tier1_automated(
        zip_path=zip_path,
        app_id=app_id,
        exe_name=exe_name,
        repo=repo,
        version=version,
        preserve_dirs=preserve_dirs,
        smoke_args=None if args.no_smoke else (args.smoke_arg or None),
        smoke_config=Path(args.smoke_config) if args.smoke_config else None,
        smoke_env_extra=smoke_env_extra or None,
        verify_pe=not args.no_pe_check,
        tool_dir=tool_dir,
    )
    print("OTA REHEARSAL " + ("OK" if ok else "FAILED: " + ", ".join(fails)), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
