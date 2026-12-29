# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: update_helper | TEMPLATE-VER: 1.8.0
"""update_helper｜在线更新三段式：查（GitHub Releases）→ 下（zip + sha256）→ 换（退出后铺目录并重启）。

核心设计边界：
  * 状态唯一写入点位于 `_PUBLISHED` 字典，外部经 `update_ready()` / `pending_cmd()` 访问器读取；
  * 校验 fail-closed：缺少 `.sha256`、哈希不匹配、压缩包存在路径越界或找不到唯一包根均中止；
  * 解压前清空 `package/` 目录并逐项校验 Zip Slip 路径越界，防止残留旧文件或恶意成员污染；
  * 替换脚本先对当前安装目录做快照并校验 `robocopy` 返回码（`>= 8` 立即中止），
    绝不在无有效回退快照时执行 `/purge`；替换失败时从快照回铺并写入 `update.failed` 标记；
  * 进程内使用非阻塞互斥锁防止并发重复触发下载写同一暂存目录，并支持打包态守卫与自定义暂存清扫；
  * 支持严格 Fail-Closed 本地纯数字回环测试源（仅 `127.0.0.1` / `[::1]`，禁重定向逃逸并绕过系统代理）；
  * 检查更新支持 `ETag`（304 免配额）、公开网页 302 跳转兜底、精细错误分类、`X-RateLimit-Reset` / `Retry-After` 精确冷却与脱敏日志。
"""
from datetime import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

try:
    from template import temp_kit
    from template import appconfig as _appconfig
    from template.appconfig import APP_ID, EXE_NAME, REPO_NAME, REPO_OWNER
except ImportError:
    import temp_kit
    import appconfig as _appconfig  # type: ignore[no-redef]
    from appconfig import APP_ID, EXE_NAME, REPO_NAME, REPO_OWNER

UPDATE_PRESERVE_DIRS = tuple(getattr(_appconfig, "UPDATE_PRESERVE_DIRS", ()) or ())

_RESERVED_WIN_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_UNSAFE_PRESERVE_CHARS = frozenset('/\\:*?"<>|&%^!;\r\n\t\x00')

REPO = f"{REPO_OWNER}/{REPO_NAME}"
CHECK_INTERVAL = 24 * 3600

UPDATE_WAIT_LIMIT = 120
UPDATE_WAIT_TICK_MS = 1000
UPDATE_SETTLE_MS = 1500
UPDATE_WAIT_BUDGET_S = UPDATE_WAIT_LIMIT * UPDATE_WAIT_TICK_MS // 1000
TEMP_PREFIX = f"{APP_ID}-update"
FAILED_MARKER_NAME = "update.failed"

_STATE = {"checked_for": "", "latest": "", "at": 0.0, "etag": "", "repo": ""}
_RATE_LIMIT = {"until": 0.0, "repo": "", "http_status": 0, "reset_at": 0.0}
_CHECK_LOCK = threading.Lock()
_MAX_COOLDOWN_S = 3600
_DEFAULT_RATE_LIMIT_COOLDOWN_S = 60
_PUBLISHED = {
    "ready": None,        # 有新版时的版本号；None 表示无可用更新
    "pending_cmd": None,  # 已就绪的一次性替换脚本路径；None 表示无待执行脚本
}
_DOWNLOAD_LOCK = threading.Lock()

_MESSAGES = {
    "zh": {
        "rate_limit_hint": (
            "（这是 GitHub 的匿名访问配额，同一网络下的其他工具也会消耗它；"
            "过几分钟再试即可，不是配置问题）"
        ),
        "rate_limit_hint_retry": (
            "（GitHub 匿名配额已用尽，同一网络下的其他工具也会共享配额；请{retry}，不是配置问题）"
        ),
        "rate_limit_cooldown": "GitHub 匿名配额冷却中，请{retry}（已本地拦截，避免重复消耗配额）",
        "retry_minutes": "在约 {minutes} 分钟后（{clock} 左右）重试",
        "retry_seconds": "在约 {seconds} 秒后重试",
        "auth_hint": "（GitHub 返回 401 鉴权失败，请检查网络代理或环境凭据配置）",
        "forbidden_hint": "（GitHub 返回 403 拒绝访问，请检查仓库权限或网络代理拦截）",
        "not_found_hint": "（未找到对应仓库或正式 Release，请确认仓库名与发布页状态）",
        "sha_missing": "校验更新包失败：发布页缺少 .sha256 校验文件，已中止更新（无法校验完整性）",
        "sha_download_missing": "发布页缺少 {stem}.zip.sha256 校验文件，已中止更新（无法校验完整性）：{exc}",
        "sha_mismatch": "更新包校验失败：sha256 对不上（期望 {wanted}…，实际 {actual}…）",
        "prev_failed": "上次自动更新失败，已回退到原版本并保留现场；详见 update.log",
        "not_frozen": "当前不是打包运行态，已拒绝执行在线更新",
        "download_busy": "已有更新正在下载或准备中，请等待当前任务完成",
        "zip_unsafe": "更新包包含非法路径或符号链接，已中止解压：{name}",
        "package_clean_failed": "无法清空更新解包目录 {path}：{exc}",
    },
    "en": {
        "rate_limit_hint": (
            " (GitHub anonymous rate limit, shared across tools on the same network; "
            "retry in a few minutes — this is not a configuration issue)"
        ),
        "rate_limit_hint_retry": (
            " (GitHub anonymous rate limit reached, shared across tools on the same network; "
            "{retry} — this is not a configuration issue)"
        ),
        "rate_limit_cooldown": "GitHub rate limit cooldown active; {retry} (skipped network call to save quota)",
        "retry_minutes": "retry in ~{minutes} min (around {clock})",
        "retry_seconds": "retry in ~{seconds}s",
        "auth_hint": " (GitHub returned 401 Unauthorized; check network proxy or credential settings)",
        "forbidden_hint": " (GitHub returned 403 Forbidden; check repository access or proxy filtering)",
        "not_found_hint": " (Repository or published release not found; check update_repo and Releases)",
        "sha_missing": "Update verification failed: missing .sha256 checksum file on release; aborted",
        "sha_download_missing": "Release is missing {stem}.zip.sha256 checksum file; aborted: {exc}",
        "sha_mismatch": "Update checksum mismatch (expected {wanted}..., got {actual}...)",
        "prev_failed": "Previous automatic update failed and was rolled back; see update.log for details",
        "not_frozen": "Online update requires a frozen executable build",
        "download_busy": "An update download is already in progress",
        "zip_unsafe": "Unsafe path or symlink entry in update archive; extraction aborted: {name}",
        "package_clean_failed": "Cannot clear update package directory {path}: {exc}",
    },
}


def _resolve_lang(lang=None) -> str:
    """解析错误提示语言：优先显式参数，否则读取 i18n 当前语言，缺省回退中文。"""
    if lang in _MESSAGES:
        return lang
    try:
        from template.i18n import current_lang
        cur = current_lang()
        if cur in _MESSAGES:
            return cur
    except Exception:
        try:
            from i18n import current_lang
            cur = current_lang()
            if cur in _MESSAGES:
                return cur
        except Exception:
            pass
    return "zh"


def _msg(key: str, lang=None, **kwargs) -> str:
    table = _MESSAGES[_resolve_lang(lang)]
    text = table[key]
    return text.format(**kwargs) if kwargs else text


def is_frozen_install() -> bool:
    """当前进程是否以打包冻结可执行文件形态运行。"""
    return bool(getattr(sys, "frozen", False))


def _cmd_exe_path() -> str:
    """返回系统目录全路径 cmd.exe，避免依赖外部 PATH 顺序。"""
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = os.path.join(system_root, "System32", "cmd.exe")
    return candidate if os.path.isfile(candidate) else "cmd.exe"

def __getattr__(name):
    """PEP 562：`UPDATE_READY` / `PENDING_CMD` 由此**派生**，模块里没有这两个全局。

    关键性质：**`from .update_helper import *` 不会搬运它们**（`import *` 只搬运 `__dict__`
    里的名字，`__getattr__` 的派生名不在其中）——于是"包门面 import * 拷出死副本"这条路径
    在结构上被切断：拿不到旧值，只会明确报"没有该属性"。

    保留这两个名字只为兼容旧读法（README 曾承诺）。⚠️ 诚实边界：模块属性**仍可被显式赋值**
    遮蔽（`update_helper.UPDATE_READY = x` 不会报错——PEP 562 只管查找，不管赋值），
    那是**蓄意的重新绑定**，不是本缺陷要防的静默拷贝；真值仍只有一个写入点 `_PUBLISHED`。
    新代码请用 `update_ready()` / `pending_cmd()`。
    """
    if name == "UPDATE_READY":
        return _PUBLISHED["ready"]
    if name == "PENDING_CMD":
        return _PUBLISHED["pending_cmd"]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# 替换脚本模板。**ASCII-only**（cmd.exe 按机器 ANSI 代码页解析；解释一律留在 Python 侧）。
# 刻意**不用括号块**：cmd 对块内 errorlevel 的解析不可靠，全程 goto（reme 实测结论）。
# 三段标签与 reme 一致：`:gone`（铺新）→ `:install_failed`（回退）→ `:install_dead`（回退也
# 失败，不启动）；收尾分 `:cleanup`（成功/放弃，删暂存）与 `:cleanup_keep`（留现场供恢复）。
_APPLY_BAT = r"""@echo off
setlocal
set "TARGET={target}"
set "STAGE={stage}"
set "WORK={work}"
set "BACKUP={backup}"
set "SNAPSHOT={snapshot}"
set "FAILED={failed}"
set "LOG={log}"
echo [{stamp}] start target=%TARGET% backup=%BACKUP% >> "%LOG%"
set "POLL=%LOG%.poll"
set /a tries=0
:wait
rem NO PIPE HERE, on purpose: the wait loop lets tasklist write a file and find
rem reads that file. (Historical: with DETACHED_PROCESS and no console the pipe
rem form blocked forever; 1.5.3 is back to CREATE_NO_WINDOW, but the file form
rem is kept because it is strictly more robust.)
rem
rem %SystemRoot%\System32 ON EVERY EXTERNAL COMMAND BELOW - never the bare name.
rem PATH is not ours to assume. Measured on one machine: `where find` ->
rem <third-party>\Git\usr\bin\find.exe FIRST (PATH index 5) and C:\Windows\System32
rem only at index 13. GNU find reads "/i" and the image name as PATH arguments, so
rem it exits 1 for every input - the "if errorlevel 1 goto gone" below then fires on
rem the FIRST tick, %tries% stays 1, :giveup is unreachable, and the wait loop never
rem waits. The update then copies over a binary that is still running. Measured in
rem real cmd.exe: pipe form, file-hit form and file-miss form all return 1.
rem Same trap applies to ping (-n means "numeric" to iputils). reme-helper has
rem carried this rule since its own update chain was written; this file was behind.
%SystemRoot%\System32\tasklist.exe /fi "imagename eq {exe}" /nh > "%POLL%" 2>nul
%SystemRoot%\System32\find.exe /i "{exe}" "%POLL%" >nul
if errorlevel 1 goto gone
set /a tries+=1
if %tries% geq {limit} goto giveup
rem Sleep one tick. NOT `ping -n 2 127.0.0.1`: that idiom means "1 second" only when
rem loopback ICMP answers - on a machine that drops it, each tick costs 2 x 4.5s
rem timeout = 9.0s (measured), so a nominal 120s budget really took ~18 minutes
rem while the log still said "120s". Start-Sleep is ICMP-free; it does pay a
rem PowerShell startup (~0.3s here, measured 1.29s per 1000ms tick), which is why
rem the timeout line below reports a lower bound instead of a precise total.
rem Spawned from a CREATE_NO_WINDOW bat (hidden console inherited by children):
rem tasklist/find/robocopy/powershell all stay windowless.
rem Absolute path for the same reason as the two lines above: never trust PATH.
%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "Start-Sleep -Milliseconds {tick_ms}" >nul 2>nul
goto wait
:gone
rem Guard the staged package BEFORE touching the install dir. An empty/exe-less STAGE can
rem come from a swept %TEMP% (sweep_stale_update_dirs only clears >1h old dirs, but a reboot
rem or a manual cleanup can still take it): robocopy would then return 0-7 with /purge and
rem WIPE the install dir, and the "start" below would pop a modal error box for a missing
rem exe - a dialog nobody can dismiss, so the bat hangs forever holding the lock.
if not exist "%STAGE%\{exe}" goto stage_invalid
rem 1.5.3: tasklist says "gone" but Windows may still hold the image briefly.
rem Measured (dsh-helper 1.8.9->1.8.10): robocopy hit ERROR 32 and the default
rem /W:30 made it wait 30s (user saw a Robocopy console and thought it hung).
rem Settle first, then copy with /R:5 /W:1 so a race costs at most a few seconds.
%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "Start-Sleep -Milliseconds {settle_ms}" >nul 2>nul
echo [{stamp}] settled after wait - copying >> "%LOG%"
rem Snapshot the CURRENT install first. The previous BACKUP is NOT deleted here: it is the
rem rollback source and is only rotated AFTER a copy that succeeded.
if exist "%SNAPSHOT%" rmdir /s /q "%SNAPSHOT%"
%SystemRoot%\System32\Robocopy.exe "%TARGET%" "%SNAPSHOT%" /e{xd_snapshot} /njh /njs /nfl /ndl /R:5 /W:1 >nul
set "SNAP_RC=%ERRORLEVEL%"
echo [{stamp}] snapshot rc=%SNAP_RC% >> "%LOG%"
if %SNAP_RC% geq 8 goto snapshot_failed
rem /purge removes files the previous version left behind.
%SystemRoot%\System32\Robocopy.exe "%STAGE%" "%TARGET%" /e /purge{xd_install} /njh /njs /nfl /ndl /R:5 /W:1 >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo [{stamp}] copied rc=%RC% >> "%LOG%"
if %RC% geq 8 goto install_failed
if not exist "{newexe}" goto install_failed
if exist "%BACKUP%" rmdir /s /q "%BACKUP%"
move /y "%SNAPSHOT%" "%BACKUP%" >nul 2>nul
start "" "{newexe}"
echo [{stamp}] done >> "%LOG%"
goto cleanup
:snapshot_failed
rem Snapshot failed: NEVER purge TARGET without a valid rollback copy.
> "%FAILED%" echo update failed {stamp}: snapshot rc=%SNAP_RC%; install untouched
echo [{stamp}] SNAPSHOT FAILED rc=%SNAP_RC% - aborting before purge; install untouched >> "%LOG%"
if exist "{newexe}" start "" "{newexe}"
goto cleanup_keep
:stage_invalid
rem Nothing was touched yet: bring the CURRENT version back and say why. Starting a
rem non-existent exe is the one thing that must never happen (modal box -> hang).
> "%FAILED%" echo update failed {stamp}: staged package has no {exe}
echo [{stamp}] STAGE INVALID - no {exe} in stage; install untouched >> "%LOG%"
if exist "{newexe}" start "" "{newexe}"
rem KEEP the scene (goto cleanup_keep, not cleanup): same rule as :install_failed.
rem The staged package looked wrong - a human may want to see WHAT was staged before
rem the 1h sweep reclaims it. Only the poll file and this script are removed.
goto cleanup_keep
:install_failed
rem robocopy: 0-7 = success, >=8 = failure. On failure NEVER start the new exe; restore the
rem previous version from the snapshot so the tool comes back, and leave a marker for the app.
> "%FAILED%" echo update failed {stamp}: install rc=%RC%
echo [{stamp}] INSTALL FAILED rc=%RC% - restoring from snapshot >> "%LOG%"
%SystemRoot%\System32\Robocopy.exe "%SNAPSHOT%" "%TARGET%" /e /purge{xd_rollback} /njh /njs /nfl /ndl /R:5 /W:1 >> "%LOG%" 2>&1
if errorlevel 8 goto install_dead
rem rc<8 means "the restore did not error", NOT "the exe is now there" - the snapshot
rem itself can be missing it. EVERY path that reaches a start must verify on its own:
rem a guard elsewhere does not prove this branch. Without this line this is a third
rem "start on a missing exe -> modal box -> hang" entry point (reviewer, 2026-09-19).
if not exist "{newexe}" goto install_dead
echo [{stamp}] restored - starting previous version >> "%LOG%"
start "" "{newexe}"
goto cleanup_keep
:install_dead
rem Last resort: the install dir is unusable and the rollback copy could not be restored.
rem Start nothing (a missing exe would open an undismissable modal box); leave the
rem marker so the next manual launch can tell the user what happened.
rem The report names only the copies that are REALLY there - the old wording always said
rem "snapshot kept at %SNAPSHOT%" even on paths where the snapshot had already been
rem rotated to %BACKUP%, i.e. it pointed the user at a path that did not exist.
set "KEPT="
if exist "%SNAPSHOT%" set "KEPT=%SNAPSHOT%"
if exist "%BACKUP%" set "KEPT=%KEPT% %BACKUP%"
if not defined KEPT set "KEPT=(none - the install dir itself is all that is left)"
echo [{stamp}] RESTORE FAILED - not starting; rollback copies kept at %KEPT% >> "%LOG%"
> "%FAILED%" echo update failed {stamp}: restore failed, no exe started; kept %KEPT%
goto cleanup_keep
:giveup
rem Wait limit hit: the old process never exited. Do not replace anything.
rem Report the MEASURED semantics: polls x ms per tick, plus the nominal budget as a
rem LOWER BOUND. Wall-clock is strictly larger (PowerShell startup per tick), so printing
rem a plain "Ns" here would be the exact lie no-ping-as-sleep exists to stop.
rem The FAILED marker is the ONLY channel that survives this process: the bat runs after
rem the app has exited, so "write it in the log only" equals "the user never learns the
rem update did not happen" (1.5.0, -1: reme semantics absorbed).
echo [{stamp}] aborted: {exe} still running after %tries% polls x {tick_ms}ms (nominal budget {budget_s}s, lower bound) >> "%LOG%"
> "%FAILED%" echo update aborted {stamp}: {exe} still running after %tries% polls x {tick_ms}ms (nominal budget {budget_s}s, lower bound)
goto cleanup
:cleanup
rem Runs on the success path: without it the staged package (~50MB/update) stays behind
rem forever. The script itself lives in %TEMP% (NOT in STAGE), so removing STAGE cannot
rem lock the running file.
if exist "%WORK%" rmdir /s /q "%WORK%"
goto cleanup_tail
:cleanup_keep
rem Keep WORK and SNAPSHOT for manual recovery; the marker makes the app notify next start.
goto cleanup_tail
:cleanup_tail
del "%POLL%" >nul 2>nul
(goto) 2>nul & del "%~f0"
"""

def _tag_to_version(tag):
    return tag[1:] if tag.startswith("v") else tag

def _version_is_newer(latest, current):
    def nums(v):
        return [int(x) for x in v.split(".") if str(x).isdigit()]
    try:
        return nums(latest) > nums(current)
    except Exception:
        return False

def update_ready():
    """有新版时的版本号，否则 None（**推荐读法**）。"""
    return _PUBLISHED["ready"]

def pending_cmd():
    """已就绪的一次性安装脚本路径，否则 None（**推荐读法**）。"""
    return _PUBLISHED["pending_cmd"]

def launch_pending_cmd(cmd=None, log=lambda *a: None):
    """在退出收尾处拉起替换脚本，返回是否已拉起。

    使用系统全路径 `cmd.exe` 与 `CREATE_NO_WINDOW`（隐藏控制台由子进程继承，
    避免 robocopy 与 powershell 弹出可见黑窗）。
    """
    cmd = cmd or _PUBLISHED["pending_cmd"]
    if not cmd or os.name != "nt":
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([_cmd_exe_path(), "/c", str(cmd)], creationflags=flags, close_fds=True)
    except OSError as exc:
        log("launch pending failed:", exc)
        return False
    log("pending update launched:", str(cmd))
    return True

def update_base_url_env_name(app_id=None) -> str:
    """派生本地回环测试源环境变量名：`<APP_ID_UC>_UPDATE_BASE_URL`。"""
    aid = str(app_id or APP_ID or "app").upper().replace("-", "_")
    return f"{aid}_UPDATE_BASE_URL"


def resolve_update_base_url(base_url=None) -> str | None:
    """校验并规整本地回环测试源地址（严格 Fail-Closed）。

    仅允许纯数字回环 `http://127.0.0.1:<port>` 与 `http://[::1]:<port>`（拒绝 `localhost`、
    外网主机、`file://`、带认证信息/查询参数/锚点或非空子路径），未配置返回 `None`。
    """
    raw = os.environ.get(update_base_url_env_name(), "") if base_url is None else str(base_url)
    raw = raw.strip()
    if not raw:
        return None
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "http":
        raise ValueError(f"update base_url must use http loopback, got scheme={parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("update base_url must not contain userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError("update base_url must not contain query or fragment")
    if parsed.path not in ("", "/"):
        raise ValueError(f"update base_url must not contain a path: {parsed.path!r}")
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "::1"):
        raise ValueError(
            f"update base_url must be numeric loopback 127.0.0.1 or ::1 (got {host!r})"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid port in update base_url: {raw!r}") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValueError(f"update base_url requires explicit port 1..65535: {raw!r}")
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _is_loopback_target_url(url: str) -> bool:
    raw = str(url or "")
    if not raw or any(ch in raw for ch in ("\\", "\r", "\n", "\t", " ")):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        return (
            parsed.scheme.lower() == "http"
            and parsed.username is None
            and parsed.password is None
            and host in ("127.0.0.1", "::1")
            and port is not None
            and 1 <= port <= 65535
        )
    except ValueError:
        return False


class _LoopbackOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """本地回环测试源专用重定向拦截器：禁止 3xx 跳出数字回环主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, str(newurl or ""))
        if not _is_loopback_target_url(resolved):
            raise urllib.error.URLError(
                f"blocked non-loopback redirect from loopback feed: {resolved}"
            )
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """捕获 3xx 跳转头而不自动跟随，用于公开网页 releases/latest 取版本号兜底。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _urlopen(req, timeout=8.0, *, loopback=False):
    if loopback:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _LoopbackOnlyRedirectHandler(),
        )
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _header_get(headers, name: str) -> str:
    if headers is None:
        return ""
    try:
        val = headers.get(name)
        if val is not None:
            return str(val).strip()
        low = name.lower()
        for k in headers.keys():
            if str(k).lower() == low:
                return str(headers.get(k) or "").strip()
    except Exception:
        pass
    return ""


def _format_retry_phrase(retry_after_s: int, reset_at: float = 0.0, lang=None) -> str:
    sec = max(1, int(retry_after_s or 0))
    if sec >= 60:
        minutes = max(1, (sec + 59) // 60)
        ts = reset_at if reset_at and reset_at > 0 else (time.time() + sec)
        clock = datetime.fromtimestamp(ts).strftime("%H:%M")
        return _msg("retry_minutes", lang=lang, minutes=minutes, clock=clock)
    return _msg("retry_seconds", lang=lang, seconds=sec)


def classify_http_error(exc, now=None) -> dict:
    """将更新检查异常分类为结构化字典，兼容无 `headers` 的轻量单测桩。"""
    now_ts = time.time() if now is None else float(now)
    code = getattr(exc, "code", None)
    try:
        http_status = int(code) if code is not None else 0
    except (TypeError, ValueError):
        http_status = 0
    headers = getattr(exc, "headers", None)
    remaining = _header_get(headers, "X-RateLimit-Remaining")
    reset_raw = _header_get(headers, "X-RateLimit-Reset")
    retry_raw = _header_get(headers, "Retry-After")

    retry_after_s = 0
    reset_at = 0.0
    if retry_raw:
        try:
            retry_after_s = max(1, min(_MAX_COOLDOWN_S, int(float(retry_raw))))
            reset_at = now_ts + retry_after_s
        except (TypeError, ValueError):
            retry_after_s = 0
    if not retry_after_s and reset_raw:
        try:
            reset_epoch = float(reset_raw)
            delta = int(round(reset_epoch - now_ts))
            if delta > 0:
                retry_after_s = max(1, min(_MAX_COOLDOWN_S, delta))
                reset_at = now_ts + retry_after_s
        except (TypeError, ValueError):
            retry_after_s = 0

    has_retry_header = retry_after_s > 0
    exc_low = str(exc or "").lower()
    if http_status == 429:
        kind = "rate_limit"
    elif http_status == 403:
        if headers is None or remaining == "0" or has_retry_header or "rate limit" in exc_low:
            kind = "rate_limit"
        else:
            kind = "forbidden"
    elif http_status == 401:
        kind = "auth"
    elif http_status == 404:
        kind = "not_found"
    elif isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
        kind = "network"
    elif isinstance(exc, (ValueError, json.JSONDecodeError)):
        kind = "invalid_response"
    else:
        kind = "unknown"

    if kind == "rate_limit" and not retry_after_s:
        retry_after_s = _DEFAULT_RATE_LIMIT_COOLDOWN_S
        reset_at = now_ts + retry_after_s

    return {
        "error_kind": kind,
        "http_status": http_status,
        "retry_after_s": retry_after_s,
        "reset_at": reset_at,
        "has_retry_header": has_retry_header,
    }


def http_error_hint(exc, lang=None):
    """将 GitHub 限频（403/429）、鉴权（401）、权限（403）或缺失（404）转为可行动提示。"""
    info = classify_http_error(exc)
    kind = info["error_kind"]
    if kind == "rate_limit":
        if info["has_retry_header"] and info["retry_after_s"] > 0:
            retry = _format_retry_phrase(info["retry_after_s"], info["reset_at"], lang=lang)
            return _msg("rate_limit_hint_retry", lang=lang, retry=retry)
        return _msg("rate_limit_hint", lang=lang)
    if kind == "auth":
        return _msg("auth_hint", lang=lang)
    if kind == "forbidden":
        return _msg("forbidden_hint", lang=lang)
    if kind == "not_found":
        return _msg("not_found_hint", lang=lang)
    return ""


def reset_check_cache():
    """清空进程内更新检查节流、ETag 与限频冷却缓存（供单测与显式重置使用）。"""
    with _CHECK_LOCK:
        _STATE.update(checked_for="", latest="", at=0.0, etag="", repo="")
        _RATE_LIMIT.update(until=0.0, repo="", http_status=0, reset_at=0.0)


def _check_update_via_web_redirect(target_repo: str, timeout: float = 8.0) -> str:
    """在 GitHub API 匿名限频时，尝试经公开 `releases/latest` 302 跳转头提取最新版本号。

    仅读取重定向 `Location`（不下载 HTML 正文），私有仓库或网络异常返回空串交由调用方回退原报错。
    """
    url = f"https://github.com/{target_repo}/releases/latest"
    opener = urllib.request.build_opener(_NoRedirectHandler())
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, headers={"User-Agent": APP_ID}, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                loc = _header_get(getattr(resp, "headers", None), "Location")
        except urllib.error.HTTPError as exc:
            try:
                if exc.code in (301, 302, 303, 307, 308):
                    loc = _header_get(getattr(exc, "headers", None), "Location")
                elif exc.code == 405 and method == "HEAD":
                    continue
                else:
                    return ""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
        except Exception:
            return ""
        if not loc:
            return ""
        parsed = urllib.parse.urlsplit(urllib.parse.urljoin(url, loc))
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() != "github.com":
            return ""
        marker = f"/{target_repo.strip('/').lower()}/releases/tag/"
        path_low = parsed.path.lower()
        if not path_low.startswith(marker):
            return ""
        tag = urllib.parse.unquote(parsed.path[len(marker):]).strip("/")
        if tag and "/" not in tag:
            return _tag_to_version(tag)
        return ""
    return ""


def _publish(latest, current_version):
    """把一次成功的检查结果发布到模块状态，返回 newer。

    仅在成功取到 latest 时调用，网络失败不会清除已发现的新版状态。
    """
    newer = bool(latest) and _version_is_newer(latest, current_version)
    _PUBLISHED["ready"] = latest if newer else None
    return newer


def _make_check_result(*, latest="", current="", newer=False, error="",
                       error_kind="", http_status=0, retry_after_s=0,
                       reset_at=0.0, from_cooldown=False):
    return {
        "latest": latest,
        "current": current,
        "newer": newer,
        "error": error,
        "error_kind": error_kind,
        "http_status": http_status,
        "retry_after_s": retry_after_s,
        "reset_at": reset_at,
        "from_cooldown": from_cooldown,
    }


def check_update(current_version, force=False, repo=None, lang=None,
                 *, log=None, base_url=None, allow_web_fallback=True):
    """进程内节流检查最新版本，返回 `dict(latest, current, newer, error, ...)`。

    兼容全部既有四键调用方，并增量返回 `error_kind` / `http_status` / `retry_after_s` /
    `reset_at` / `from_cooldown`。支持：
    - 本地纯数字回环测试源（`base_url=` 或 `<APP_ID_UC>_UPDATE_BASE_URL`，Fail-Closed）；
    - `ETag`（`304 Not Modified` 免扣 GitHub 匿名配额）；
    - 限频精确冷却短路（避免冷却期内连点重复消耗共享配额）；
    - 真实 GitHub API 限频时可选走公开 `releases/latest` 302 重定向兜底取版本号。
    """
    target_repo = str(repo or REPO)
    resolved_base = resolve_update_base_url(base_url)
    is_loopback = resolved_base is not None
    if is_loopback and log is not None:
        log("[WARN] update check using loopback feed:", resolved_base)

    now = time.time()
    cached_etag = ""
    cached_latest = ""
    with _CHECK_LOCK:
        if (not is_loopback and not force
                and _STATE.get("checked_for") == current_version
                and _STATE.get("repo") == target_repo
                and now - _STATE.get("at", 0.0) < CHECK_INTERVAL):
            latest = _STATE["latest"]
            return _make_check_result(
                latest=latest, current=current_version,
                newer=_publish(latest, current_version),
            )
        if not is_loopback and _RATE_LIMIT.get("repo") == target_repo:
            until = float(_RATE_LIMIT.get("until", 0.0) or 0.0)
            if now < until:
                rem = max(1, int(round(until - now)))
                retry = _format_retry_phrase(rem, until, lang=lang)
                msg = _msg("rate_limit_cooldown", lang=lang, retry=retry)
                if log is not None:
                    log("update check skipped (rate-limit cooldown):",
                        f"status={_RATE_LIMIT.get('http_status', 0)} retry_after={rem}s")
                return _make_check_result(
                    current=current_version,
                    error=msg,
                    error_kind="rate_limit",
                    http_status=int(_RATE_LIMIT.get("http_status", 0) or 0),
                    retry_after_s=rem,
                    reset_at=until,
                    from_cooldown=True,
                )
        if not is_loopback and _STATE.get("repo") == target_repo:
            cached_etag = str(_STATE.get("etag") or "")
            cached_latest = str(_STATE.get("latest") or "")

    api_url = (
        f"{resolved_base}/repos/{target_repo}/releases/latest"
        if is_loopback
        else f"https://api.github.com/repos/{target_repo}/releases/latest"
    )
    headers = {"Accept": "application/vnd.github+json", "User-Agent": APP_ID}
    if cached_etag and cached_latest and not is_loopback:
        headers["If-None-Match"] = cached_etag

    try:
        req = urllib.request.Request(api_url, headers=headers)
        with _urlopen(req, timeout=8, loopback=is_loopback) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            resp_etag = _header_get(getattr(resp, "headers", None), "ETag")
        latest = _tag_to_version(str(data.get("tag_name") or ""))
        if not latest:
            raise ValueError("release has no tag_name")
        if not is_loopback:
            with _CHECK_LOCK:
                _STATE.update(
                    checked_for=current_version, latest=latest,
                    at=time.time(), etag=resp_etag, repo=target_repo,
                )
                if _RATE_LIMIT.get("repo") == target_repo:
                    _RATE_LIMIT.update(until=0.0, repo="", http_status=0, reset_at=0.0)
        return _make_check_result(
            latest=latest, current=current_version,
            newer=_publish(latest, current_version),
        )
    except urllib.error.HTTPError as exc:
        try:
            if exc.code == 304 and cached_latest and not is_loopback:
                with _CHECK_LOCK:
                    _STATE.update(checked_for=current_version, latest=cached_latest, at=time.time())
                return _make_check_result(
                    latest=cached_latest, current=current_version,
                    newer=_publish(cached_latest, current_version),
                )
            info = classify_http_error(exc)
            err_text = str(exc) + http_error_hint(exc, lang=lang)
        finally:
            try:
                exc.close()
            except Exception:
                pass
        if info["error_kind"] == "rate_limit" and allow_web_fallback and not is_loopback:
            web_latest = _check_update_via_web_redirect(target_repo, timeout=8.0)
            if web_latest:
                if log is not None:
                    log("update check: API rate-limited; resolved via web redirect:", web_latest)
                with _CHECK_LOCK:
                    _STATE.update(
                        checked_for=current_version, latest=web_latest,
                        at=time.time(), etag="", repo=target_repo,
                    )
                return _make_check_result(
                    latest=web_latest, current=current_version,
                    newer=_publish(web_latest, current_version),
                )
        if info["error_kind"] == "rate_limit" and not is_loopback:
            with _CHECK_LOCK:
                _RATE_LIMIT.update(
                    until=info["reset_at"],
                    repo=target_repo,
                    http_status=info["http_status"],
                    reset_at=info["reset_at"],
                )
        if log is not None:
            log("update check failed:",
                f"kind={info['error_kind']} status={info['http_status']} retry_after={info['retry_after_s']}s")
        return _make_check_result(
            current=current_version,
            error=err_text,
            error_kind=info["error_kind"],
            http_status=info["http_status"],
            retry_after_s=info["retry_after_s"],
            reset_at=info["reset_at"],
        )
    except Exception as exc:
        info = classify_http_error(exc)
        err_text = str(exc) + http_error_hint(exc, lang=lang)
        if log is not None:
            log("update check failed:", f"kind={info['error_kind']} err={exc}")
        return _make_check_result(
            current=current_version,
            error=err_text,
            error_kind=info["error_kind"],
            http_status=info["http_status"],
            retry_after_s=info["retry_after_s"],
            reset_at=info["reset_at"],
        )

def _download(url, dest, timeout=120.0, progress=None, *, loopback=False):
    """流式下载到 dest。`progress(done, total)` 可选（total 可能为 0）；回调异常绝不影响下载。"""
    req = urllib.request.Request(url, headers={"User-Agent": APP_ID})
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with _urlopen(req, timeout=timeout, loopback=loopback) as resp, open(dest, "wb") as f:
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            total = 0
        done = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress is not None:
                try:
                    progress(done, total)
                except Exception:
                    pass   # 进度条坏了也不能弄死下载

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def verify_zip_sha256(zip_path, sha_text, lang=None):
    """校验下载包 sha256，返回 `(ok, message)`；期望值缺失按失败中止（fail-closed）。"""
    wanted = str(sha_text or "").strip()
    if not wanted:
        return False, _msg("sha_missing", lang=lang)
    wanted = wanted.split()[0].strip().lower()
    actual = _sha256(str(zip_path)).lower()
    if wanted != actual:
        return False, _msg("sha_mismatch", lang=lang, wanted=wanted[:12], actual=actual[:12])
    return True, ""

def _normalize_preserve_dirs(preserve_dirs=None):
    """校验并规整在线更新保留目录白名单（仅允许安全的单段一级子目录名，fail-closed）。"""
    raw = UPDATE_PRESERVE_DIRS if preserve_dirs is None else preserve_dirs
    if isinstance(raw, (str, bytes)):
        raise TypeError("preserve_dirs must be a sequence of directory names, not a bare string")
    out = []
    seen = set()
    for item in (raw or ()):
        if not isinstance(item, str):
            raise TypeError(f"preserve_dirs entry must be str, got {type(item).__name__}")
        if not item or item != item.strip() or item.endswith("."):
            raise ValueError(f"invalid preserve dir name (empty/whitespace/trailing dot): {item!r}")
        if item in (".", ".."):
            raise ValueError(f"invalid preserve dir name: {item!r}")
        if any((ch in _UNSAFE_PRESERVE_CHARS) or (ord(ch) < 32) or (ord(ch) == 127) for ch in item):
            raise ValueError(f"unsafe character in preserve dir name: {item!r}")
        if item.split(".")[0].lower() in _RESERVED_WIN_NAMES:
            raise ValueError(f"Windows reserved name not allowed in preserve_dirs: {item!r}")
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return tuple(out)


def _normalize_bat_dir(path_val, label, forbid_drive_root=False):
    """规整写入 bat 变量的目录路径，去除末尾斜杠以防 `%TARGET%\\<dir>` 拼出双反斜杠导致 `/XD` 静默失配。"""
    raw = str(path_val or "").strip()
    if not raw:
        raise ValueError(f"{label} must not be empty")
    norm = os.path.normpath(raw)
    is_drive_root = (
        (len(norm) == 3 and norm[1] == ":" and norm[2] in ("\\", "/"))
        or norm in ("\\", "/")
    )
    if is_drive_root:
        if forbid_drive_root:
            raise ValueError(f"{label} cannot be a bare drive root when preserve_dirs is set: {raw!r}")
        return norm
    return norm.rstrip("\\/")


def _format_xd_args(dir_names, root_vars):
    if not dir_names:
        return ""
    quoted = [f'"{rv}\\{name}"' for name in dir_names for rv in root_vars]
    return " /XD " + " ".join(quoted)


def build_apply_script(target_dir, stage_dir, work_dir, backup_dir, log_path,
                       limit=UPDATE_WAIT_LIMIT, snapshot_dir=None, failed_marker=None,
                       exe_name=None, preserve_dirs=None):
    """生成替换脚本文本（**纯函数**，便于回归断言其语义要点）。

    语义要点（缺一即回归，见 README）：镜像名等待旧进程退出且**不用管道**、等待上限、
    备份在 target 之外、**替换前先快照且成功才轮转**、**检查 rc 且失败回铺不启动**、
    失败写 marker、`/e /purge` 铺新、可选 `/XD` 保留目录白名单（同时保护快照、覆写与回滚）、
    成功与放弃都走收尾、脚本自删。
    """
    pdirs = _normalize_preserve_dirs(preserve_dirs)
    work_dir = Path(work_dir)
    if snapshot_dir is None:
        snapshot_dir = work_dir.parent / "_backup.pre"
    if failed_marker is None:
        failed_marker = failed_marker_path(work_dir)
    forbid_root = bool(pdirs)
    norm_target = _normalize_bat_dir(target_dir, "target_dir", forbid_drive_root=forbid_root)
    norm_stage = _normalize_bat_dir(stage_dir, "stage_dir", forbid_drive_root=forbid_root)
    norm_snapshot = _normalize_bat_dir(snapshot_dir, "snapshot_dir", forbid_drive_root=forbid_root)
    return _APPLY_BAT.format(
        target=norm_target, stage=norm_stage, work=work_dir, backup=backup_dir,
        snapshot=norm_snapshot, failed=failed_marker, log=log_path,
        # update_helper/#32：`exe_name=` 是**给测试用的替身口子** —— l-s2t 的 4 处测试刻意渲染
        # `probe.exe` / `probe.vbs` 而不是真 exe，那是 「替身必须存在」纪律在 bat
        # 渲染层的落实（避免渲染成真 exe 名、被误当真实更新执行）。缺省仍走 `EXE_NAME`。
        exe=(exe_name or EXE_NAME),
        newexe=os.path.join(norm_target, (exe_name or EXE_NAME)),
        limit=limit, tick_ms=UPDATE_WAIT_TICK_MS, settle_ms=UPDATE_SETTLE_MS,
        # 1.4.4：budget **必须与 limit 同源**。旧写法传模块常量 `UPDATE_WAIT_BUDGET_S`
        # （按 UPDATE_WAIT_LIMIT=120 算），调用方传 `limit=2` 时会渲染出
        # "2 polls x 1000ms (nominal budget 120s)"——一句不可能的话。
        budget_s=limit * UPDATE_WAIT_TICK_MS // 1000,
        stamp=time.strftime("%Y-%m-%d %H:%M:%S"),
        xd_snapshot=_format_xd_args(pdirs, ("%TARGET%",)),
        xd_install=_format_xd_args(pdirs, ("%TARGET%", "%STAGE%")),
        xd_rollback=_format_xd_args(pdirs, ("%TARGET%", "%SNAPSHOT%")),
    )

def failed_marker_path(update_dir):
    """失败 marker 的位置：用户在数据区一眼能看到，且与暂存目录分开（暂存会被删）。"""
    return Path(update_dir).parent / FAILED_MARKER_NAME

def pop_failed_update_note(update_dir, log=lambda *a: None, lang=None):
    """读取上次更新失败的 marker，按当前语言返回提示文案（无 marker 返回空串）并删除 marker。

    严格遵守先读后报再删顺序：删除失败只记日志，仍将提示返回给调用方。
    """
    marker = failed_marker_path(update_dir)
    try:
        if not marker.is_file():
            return ""
        detail = marker.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        log("failed-update marker read error:", exc)
        return ""
    log("previous update failed:", detail)
    try:
        marker.unlink()
    except OSError as exc:
        log("failed-update marker not removed (will report again):", exc)
    resolved_lang = _resolve_lang(lang)
    base = _msg("prev_failed", lang=resolved_lang)
    if not detail:
        return base
    return f"{base}（{detail}）" if resolved_lang == "zh" else f"{base} ({detail})"

def resolve_staged_dir(update_dir, exe_name=None):
    """解压后确定"要铺的包根"（1.5.1 修复；纯函数，便于回归断言）。

    判据**与目录名/版本号无关**（命名规则：目录与 exe 名都不携带版本号，版本只进
    exe 的 PE 文件属性）：
      1. 扁平 zip：exe 就在解压根目录；
      2. 嵌套包：**恰好一个**顶层目录里直接含 exe——目录叫什么都行
         （发布约定是稳定的 ``<APP_ID>/``，但不把名字当判据，避免"资产名 vs 解压
         目录名"这类漂移再次变成更新故障）。

    0 个含 exe 的顶层目录、或出现多个（歧义）都抛 ``RuntimeError``（**fail-closed**）：
    绝不把暂存根（还放着 zip 与 ``.sha256``）当成包根——1.5.0 的故障正是"按名字猜 +
    兜底"，兜底把暂存根当成了包根，替换脚本因此 ``STAGE INVALID``。
    """
    update_dir = Path(update_dir)
    _exe = exe_name or EXE_NAME
    if (update_dir / _exe).is_file():
        return update_dir
    candidates = [p for p in update_dir.iterdir() if p.is_dir() and (p / _exe).is_file()]
    if len(candidates) == 1:
        return candidates[0]
    raise RuntimeError(
        "staged exe missing after extract: %s not found under %s as a flat file "
        "or inside exactly one top-level folder (found %d candidate folder(s))"
        % (_exe, update_dir, len(candidates))
    )


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    """判断 zip 成员是否为符号链接条目（Unix 权限位 S_IFLNK = 0o120000）。"""
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _validate_zip_member(name: str, dest_root: Path, info: zipfile.ZipInfo, lang=None) -> None:
    """校验单个 zip 成员路径，阻断绝对路径、盘符/冒号数据流、`..` 遍历与符号链接。"""
    if not name or "\x00" in name or _is_zip_symlink(info):
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name))
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or PurePosixPath(normalized).is_absolute():
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name))
    win_path = PureWindowsPath(name)
    if win_path.drive or win_path.is_absolute():
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name))
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." or ":" in part for part in parts):
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name))
    target = (dest_root / Path(*parts)).resolve() if parts else dest_root.resolve()
    root_resolved = dest_root.resolve()
    try:
        common = os.path.commonpath([os.path.normcase(str(root_resolved)), os.path.normcase(str(target))])
    except ValueError as exc:
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name)) from exc
    if common != os.path.normcase(str(root_resolved)):
        raise RuntimeError(_msg("zip_unsafe", lang=lang, name=name))


def _safe_extract_zip(zip_path: Path, dest_dir: Path, lang=None) -> None:
    """逐项校验所有成员路径合法后再解压到 `dest_dir`，任何越界项均在落盘前中止。"""
    with zipfile.ZipFile(str(zip_path)) as z:
        infos = z.infolist()
        for info in infos:
            _validate_zip_member(info.filename, dest_dir, info, lang=lang)
        z.extractall(str(dest_dir))


def _prepare_clean_package_dir(package_dir: Path, lang=None) -> None:
    """解压前彻底清空 `package/` 目录（先清只读再删除），防止残留旧文件污染包根解析。"""
    if package_dir.exists():
        temp_kit.clear_readonly(package_dir)
        try:
            shutil.rmtree(package_dir)
        except OSError as exc:
            raise RuntimeError(_msg("package_clean_failed", lang=lang, path=package_dir, exc=exc)) from exc
    package_dir.mkdir(parents=True, exist_ok=True)


def _write_apply_script(script_path: Path, text: str) -> None:
    """将替换脚本统一按 CRLF 行尾安全落盘。

    先将正文统一规范化为 Windows CRLF（`\\r\\n`），确保 `cmd.exe` 的 `goto` 标签偏移解析稳定；
    系统 ANSI 代码页（mbcs）可无损编码时直接按 mbcs 写入；
    路径包含 ANSI 代码页无法表示的 Unicode 字符时，注入 `chcp 65001 >nul` 并按无 BOM UTF-8 写入，
    避免字符被替换为 `?` 而破坏真实路径。
    """
    crlf_text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    try:
        raw = crlf_text.encode("mbcs", errors="strict")
    except (LookupError, UnicodeEncodeError):
        if crlf_text.startswith("@echo off\r\n"):
            utf8_text = "@echo off\r\nchcp 65001 >nul\r\n" + crlf_text[len("@echo off\r\n"):]
        else:
            utf8_text = "chcp 65001 >nul\r\n" + crlf_text
        script_path.write_bytes(utf8_text.encode("utf-8"))
        return
    script_path.write_bytes(raw)


def download_and_prepare(latest, target_dir, update_dir, log=lambda *a: None,
                         backup_dir=None, snapshot_dir=None, repo=None, exe_name=None,
                         progress=None, require_frozen=False, lang=None, preserve_dirs=None,
                         *, base_url=None):
    """下载 zip（sha256 校验）→ 清空并安全解包 → 生成退出时执行的一次性替换脚本。

    安全与防呆约束：
    - `require_frozen=True` 时仅允许打包冻结态执行（默认 `False` 以兼容本地 OTA 验收测试）；
    - 进程内非阻塞互斥锁防止并发重复点击同时写入同一暂存目录；
    - 先建 `update_dir` 再写入 `.temp-kit-staging` 标记；
    - 解压前清空 `<update_dir>/package/` 并逐项校验 Zip Slip 路径越界；
    - 包根按解压内容解析，支持扁平 zip 与单一顶层目录，0 个或多个候选均中止；
    - `preserve_dirs` 为 `None` 时默认读取 `appconfig.UPDATE_PRESERVE_DIRS`；非空时在下载前即做合法性校验（fail-closed）；
    - `base_url`（或 `<APP_ID_UC>_UPDATE_BASE_URL`）仅允许纯数字回环测试源，强制绕过系统代理且不降级 `.sha256` / Zip Slip 校验。
    """
    if require_frozen and not is_frozen_install():
        raise RuntimeError(_msg("not_frozen", lang=lang))
    pdirs = _normalize_preserve_dirs(preserve_dirs)
    resolved_base = resolve_update_base_url(base_url)
    is_loopback = resolved_base is not None
    if is_loopback:
        log("[WARN] update download using loopback feed:", resolved_base)
    if not _DOWNLOAD_LOCK.acquire(blocking=False):
        raise RuntimeError(_msg("download_busy", lang=lang))
    try:
        update_dir = Path(update_dir)
        os.makedirs(str(update_dir), exist_ok=True)
        temp_kit.mark_staging(update_dir)
        target_repo = repo or REPO
        base = (
            f"{resolved_base}/{target_repo}/releases/download/v{latest}"
            if is_loopback
            else f"https://github.com/{target_repo}/releases/download/v{latest}"
        )
        stem = f"{APP_ID}-{latest}-windows-x64"
        zip_path = update_dir / (stem + ".zip")
        log("downloading", stem)
        if is_loopback:
            _download(f"{base}/{stem}.zip", str(zip_path), progress=progress, loopback=True)
        else:
            _download(f"{base}/{stem}.zip", str(zip_path), progress=progress)
        sha_path = str(zip_path) + ".sha256"
        try:
            if is_loopback:
                _download(f"{base}/{stem}.zip.sha256", sha_path, loopback=True)
            else:
                _download(f"{base}/{stem}.zip.sha256", sha_path)
        except urllib.error.URLError as exc:
            raise RuntimeError(
                _msg("sha_download_missing", lang=lang, stem=stem, exc=exc)
            ) from exc
        with open(sha_path, "r", encoding="utf-8") as fh:
            sha_text = fh.read()
        ok, detail = verify_zip_sha256(zip_path, sha_text, lang=lang)
        if not ok:
            raise RuntimeError(detail)
        log("sha256 ok")
        package_dir = update_dir / "package"
        _prepare_clean_package_dir(package_dir, lang=lang)
        _safe_extract_zip(zip_path, package_dir, lang=lang)
        staged = resolve_staged_dir(package_dir, exe_name=exe_name)
        if backup_dir is None:
            backup_dir = update_dir.parent / "_backup"
        log_path = update_dir.parent / "update.log"
        text = build_apply_script(target_dir, staged, update_dir, backup_dir, log_path,
                                  snapshot_dir=snapshot_dir, exe_name=exe_name,
                                  preserve_dirs=pdirs)
        script = Path(tempfile.gettempdir()) / f"{APP_ID}-update.bat"
        _write_apply_script(script, text)
        _PUBLISHED["pending_cmd"] = str(script)
        log("update staged:", str(staged), "->", str(target_dir), "(bat %s)" % script)
        return str(script)
    finally:
        _DOWNLOAD_LOCK.release()


def _latest_mtime(path: Path) -> float:
    """计算目录及其直属条目的最新修改时间，避免活跃暂存被误判过期。"""
    latest = path.stat().st_mtime
    if path.is_dir():
        try:
            for child in path.iterdir():
                try:
                    latest = max(latest, child.stat().st_mtime)
                except OSError:
                    continue
        except OSError:
            pass
    return latest


def _remove_stale_path(path: Path, cutoff: float) -> bool:
    try:
        if _latest_mtime(path) >= cutoff:
            return False
        if path.is_dir():
            temp_kit.clear_readonly(path)
            shutil.rmtree(path, ignore_errors=True)
            return not path.exists()
        path.unlink()
        return True
    except OSError:
        return False


def sweep_stale_update_dirs(max_age=3600.0, extra_dirs=None):
    """清扫超过 `max_age` 秒的过期更新暂存目录与替换脚本，返回清理个数。

    默认清扫系统 `%TEMP%` 下的 `<APP_ID>-update*`（含暂存目录与 `<APP_ID>-update.bat`）。
    传入 `extra_dirs`（单个路径或路径序列，例如工具数据区的 `UPDATE_DIR` 或工具临时根）时，
    同步清扫其中过期的暂存目录与标记暂存；活跃未超时的更新产物保持不动，清扫失败不外抛。
    """
    removed = 0
    try:
        cutoff = time.time() - max_age
        for path in Path(tempfile.gettempdir()).glob(TEMP_PREFIX + "*"):
            if _remove_stale_path(path, cutoff):
                removed += 1
        if extra_dirs is not None:
            dirs = [extra_dirs] if isinstance(extra_dirs, (str, os.PathLike)) else list(extra_dirs)
            for item in dirs:
                if not item:
                    continue
                target = Path(item)
                if not target.exists():
                    continue
                if target.is_file():
                    if _remove_stale_path(target, cutoff):
                        removed += 1
                    continue
                if target.name.startswith(TEMP_PREFIX) or temp_kit.is_managed_staging(target):
                    if _remove_stale_path(target, cutoff):
                        removed += 1
                    continue
                try:
                    children = list(target.iterdir())
                except OSError:
                    continue
                for child in children:
                    if child.name.startswith(TEMP_PREFIX) or temp_kit.is_managed_staging(child):
                        if _remove_stale_path(child, cutoff):
                            removed += 1
    except Exception:
        return removed
    return removed
