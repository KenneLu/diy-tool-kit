# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: temp_kit | TEMPLATE-VER: 1.2.0
"""temp_kit｜软件临时目录与崩溃日志公共组件（按工具隔离，四层清理）。

路径约定：
  * 临时根目录：`%TEMP%\\<APP_ID>\\`（可通过 `<APP_ID 派生>_SCRATCH_DIR` 覆盖父目录）；
  * 临时子目录：`%TEMP%\\<APP_ID>\\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>\\`；
  * 崩溃日志：首选 `<LOG_DIR>\\crash\\<场景>-<时间戳>-<随机>.log`，一件一文件、保留最近 10 份；
    首选目录不可写时兜底到 `%TEMP%\\<APP_ID>\\crash\\` 并打印警告，兜底目录显式排除在清理和泄漏校验之外。

四层清理机制：
  1. 退出删：正常退出时通过 `rmtree_cleanup()` 删除自建目录并回读确认；
  2. 退出钩子：异常退出或 `sys.exit` 时通过 `atexit` 自动兜底回收本进程登记目录；
  3. 保留上限：启动清扫 `sweep()` 最多保留最近 `KEEP_RECENT`（3）个标准命名目录；
  4. 年龄上限：`sweep()` 清理超过 `MAX_AGE_SEC`（24 小时）的标准命名目录。

带有标记文件 `.temp-kit-staging` 的更新暂存目录不参与普通临时目录计数，由 `update_helper` 单独管理。
"""
import atexit
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from pathlib import Path

try:  # 参数卡（工具自持，借条外）；无卡时用 kit 出厂默认
    from template.appconfig import APP_ID
except ImportError:  # pragma: no cover - kit 独立使用
    APP_ID = "my-helper"

# LOG_DIR 必须**惰性**取：template.paths 在导入时就把 USER_DATA_DIR/LOG_DIR 算死，
# 而测试/工具常在 import 之后才设 DSH_HELPER_DATA_DIR（如 tests/_cleanup）。
_LOG_DIR = None


def _log_dir():
    global _LOG_DIR
    if _LOG_DIR is None:
        try:
            from template.paths import LOG_DIR as _path_log_dir
            _LOG_DIR = _path_log_dir
        except ImportError:  # pragma: no cover - kit 独立使用
            _LOG_DIR = Path(tempfile.gettempdir()) / APP_ID / "logs"
    return _LOG_DIR

# ---- 参数（工具侧不写，一律走这里） ----
KEEP_RECENT = 3                 # 保留最近 N 个
MAX_AGE_SEC = 24 * 60 * 60      # 年龄上限 24 小时
CRASH_KEEP = 10                 # 崩溃日志保留份数（对齐 Windows WER DumpCount=10）
CRASH_DIR_NAME = "crash"        # 崩溃日志目录名（<LOG_DIR>\crash 与 %TEMP%\<APP_ID>\crash 共用）
_RAND_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"

# 标准临时目录的命名：<场景>-<YYYYMMDD-HHMMSS>-<6位随机>
_ENTRY_RE = re.compile(r"^.+-\d{8}-\d{6}-[a-z0-9]{6}$")
_TS_FORMAT = "%Y%m%d-%H%M%S"

# 登记表：本进程建的目录（供退出钩子兜底；进程消失即失效，硬崩溃靠下次启动 sweep）
_LIVE = {}
# 退出兜底清理过的根（崩溃证据）。测试可断言它为空——非空即"有测试中途崩溃过"。
SWEPT = []


def _rand6():
    return "".join(secrets.choice(_RAND_ALPHABET) for _ in range(6))


def _emit(log, message):
    """清理证据：有 log 回调走回调，否则走标准日志。"""
    if log is not None:
        try:
            log(message)
            return
        except Exception:
            pass
    logger = logging.getLogger(APP_ID)
    if logger.handlers:
        try:
            logger.info(message)
            return
        except Exception:
            pass
    print(message, flush=True)


def _scratch_env_name():
    """CI 隔离开关的环境变量名：``<APP_ID 大写、`-`→`_`_SCRATCH_DIR``。

    例：`DSH_HELPER_SCRATCH_DIR` / `OPENCODEX_HELPER_SCRATCH_DIR` /
    `LOCAL_SPEAK2TEXT_SCRATCH_DIR`。设为某目录时，临时根 = ``<该目录>\\<APP_ID>\\``。
    """
    return APP_ID.upper().replace("-", "_") + "_SCRATCH_DIR"


def temp_root():
    """本工具的临时根：``%TEMP%\\<APP_ID>\\``；``<APP_ID 大写>_SCRATCH_DIR`` 可覆盖父目录。

    覆盖后临时根 = ``<该目录>\\<APP_ID>\\``（**工具名仍是目录名**，归属清晰不变）。
    """
    base = (os.environ.get(_scratch_env_name()) or "").strip()
    if base:
        return Path(base) / APP_ID
    return Path(tempfile.gettempdir()) / APP_ID


def is_update_staging(name):
    """名字是否形如 update 暂存（``<APP_ID>-update*``）——**仅用于警告，不用于豁免**。

    ⚠️ 名字前缀**会被仿冒**（任何泄漏都能叫 ``<APP_ID>-update-xxx``）。豁免**只认**
    ``mark_staging`` 写的**标记文件**（工具自己写的，不可仿冒）。前缀命中但无标记时，
    按**普通残留**处理并打印警告（``_prefix_only``）。
    **弃用条件**：4 工具全部走 ``mark_staging`` 后删除本函数（或降级为纯探针）。
    """
    return name.startswith(APP_ID + "-update")


# update 暂存的标记文件名（写在暂存目录内；门禁/sweep 据此识别，不靠名字）
STAGING_MARKER = ".temp-kit-staging"


def mark_staging(path):
    """给 update 暂存目录写入识别标记文件（目录不存在时自动创建）。"""
    try:
        target = Path(path)
        target.mkdir(parents=True, exist_ok=True)
        (target / STAGING_MARKER).write_text(
            "temp_kit update staging (managed by update_helper)\n", encoding="utf-8")
    except OSError:
        pass


def is_managed_staging(path):
    """``path`` 是否是打了标记的 update 暂存目录（按**标记文件**识别）。

    豁免**只认这个**——标记是工具自己写的、**不可仿冒**；名字前缀任何人都能起。
    """
    try:
        return Path(path, STAGING_MARKER).is_file()
    except OSError:
        return False


def _prefix_only(path, name):
    """前缀命中但**无标记**——疑似旧残留/仿冒。

    **不豁免**（豁免只认标记文件，标记是工具自己写的、不可仿冒；名字前缀任何人都能起）。
    仅用于**警告**，提示「按普通残留处理」。
    """
    return is_update_staging(name) and not is_managed_staging(path)


# ---- 门禁：跑测试前后扫 `%TEMP%\<APP_ID>\`（收窄：只认工具目录本身），本次新增 = 0 ----

def _gate_baseline_path():
    """门禁基线文件：放工具仓 ``build/``（dev 态=仓库根，不落在 %TEMP% 里被自己扫到）。"""
    try:
        from template.paths import RUN_DIR
    except ImportError:  # pragma: no cover - kit 独立使用
        RUN_DIR = Path.cwd()
    return Path(RUN_DIR) / "build" / "temp-baseline.txt"


def gate_entries(warn=None):
    """扫描本工具临时根目录 `temp_root()`（默认 `%TEMP%\\<APP_ID>\\`，支持 `<APP_ID>_SCRATCH_DIR` 重定向）内的条目。

    排除项：
    - 带有标记文件 `.temp-kit-staging` 的更新暂存目录；
    - 崩溃日志兜底目录 `crash`（存在时打印警告但不计入泄漏）。
    """
    emit = warn if warn is not None else (lambda msg: print(msg, flush=True))
    root = temp_root()
    out = set()
    try:
        if root.is_dir():
            for p in root.iterdir():
                if p.name == CRASH_DIR_NAME:
                    emit("[GATE][WARN] %s exists (crash-log fallback was triggered; "
                         "evidence, not a leak)" % p.name)
                    continue
                if is_managed_staging(p):
                    continue
                if _prefix_only(p, p.name):
                    emit("[GATE][WARN] %s matches <APP_ID>-update* but has no marker - "
                         "treating as a normal residue (legacy or spoof)" % p.name)
                out.add(p.name)
    except OSError:
        pass
    return sorted(out)


def legacy_entries():
    """旧形态残留（`%TEMP%\\<APP_ID>-*`，在 `%TEMP%` 根）；**仅观察，不进判据**。

    这些是旧版本/旧测试的产物（如 `dsh-helper-show-*`），由**存量一次性清理**处理；
    门禁**收窄**后不再覆盖它们，故此函数供构建/人工**警告级**查看（不报红）。
    """
    temp = Path(tempfile.gettempdir())
    prefix = APP_ID
    out = []
    try:
        for p in temp.iterdir():
            if p.name != prefix and p.name.startswith(prefix):
                out.append(p.name)
    except OSError:
        pass
    return sorted(out)


def gate_save(path=None):
    """保存门禁基线（跑测试前调用）。"""
    path = Path(path) if path is not None else _gate_baseline_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = gate_entries()
    path.write_text("\n".join(entries), encoding="utf-8")
    return len(entries)


def gate_check(path=None):
    """与基线比对；返回 ``(ok, new_entries)``——ok=True 即无新增（无泄漏）。"""
    path = Path(path) if path is not None else _gate_baseline_path()
    before = set(path.read_text(encoding="utf-8").splitlines()) if path.exists() else set()
    after = gate_entries()
    new = sorted(set(after) - before)
    return (not new), new


def scratch_dir(scene="scratch"):
    """建一个临时目录：``%TEMP%\\<APP_ID>\\<scene>-<时间戳>-<6位随机>\\``。

    建好即登记，供退出钩子兜底。
    """
    root = temp_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / ("%s-%s-%s" % (scene, time.strftime(_TS_FORMAT), _rand6()))
    path.mkdir(parents=True, exist_ok=False)
    _LIVE[str(path)] = scene
    return path


def _path_is_under(file_path, directory) -> bool:
    """判断文件路径是否位于指定目录之内（大小写规范化，兼容 Windows 盘符与符号链接）。"""
    try:
        target_dir = os.path.normcase(os.path.realpath(str(directory)))
        candidate = os.path.normcase(os.path.realpath(str(file_path)))
        return os.path.commonpath([target_dir, candidate]) == target_dir
    except (OSError, ValueError):
        return False


def _drop_log_handlers(target_dir=None):
    """仅关闭并移除 `baseFilename` 落在 `target_dir` 内的文件日志处理器。

    不调用全局 `logging.shutdown()`，绝不摘除 `%LOCALAPPDATA%` 等外部目录的主应用日志处理器，
    避免产品启动清扫或单测清理误伤正在运行的主日志流。
    """
    if target_dir is None:
        return 0
    closed = 0
    loggers = [logging.root]
    for obj in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(obj, logging.Logger):
            loggers.append(obj)
    for lg in loggers:
        for handle in lg.handlers[:]:
            base_file = getattr(handle, "baseFilename", None)
            if not base_file or not _path_is_under(base_file, target_dir):
                continue
            try:
                handle.close()
            except Exception:
                pass
            try:
                lg.removeHandler(handle)
                closed += 1
            except Exception:
                pass
    return closed


def clear_readonly(path):
    """递归清掉只读位——只读文件在 Windows 上删不掉（``os.unlink`` → PermissionError）。

    用 ``os.chmod`` 而不是起 ``attrib.exe``：**不产生任何子进程**（构建机上起控制台
    子进程会在用户桌面闪黑框）。实测：``os.chmod(p, stat.S_IREAD)`` 后 ``os.remove``
    报 PermissionError；``os.chmod(p, stat.S_IWRITE)`` 后即可删除。
    """
    root = Path(path)
    if not root.exists():
        return
    for p in [root, *root.rglob("*")]:
        try:
            os.chmod(p, stat.S_IWRITE)
        except OSError:
            pass


def rmtree_cleanup(path, tries=10, delay=0.2):
    """删掉临时目录；**返回 True 仅当删后回读确认不存在**。

    先解只读、再放日志句柄、再删；对瞬时锁重试，每次重试前重做前两步（句柄可能在
    删除过程中被重新建立——``log_kit`` 的 ``get_logger`` 是惰性 + 模块级缓存）。
    删成功即从登记表注销。
    """
    path = str(path)
    for _ in range(max(1, tries)):
        clear_readonly(path)
        _drop_log_handlers(path)
        try:
            shutil.rmtree(path, ignore_errors=True)
        except Exception:
            pass
        if not os.path.exists(path):
            _LIVE.pop(path, None)
            return True
        time.sleep(delay)
    return not os.path.exists(path)


def sweep(max_age=MAX_AGE_SEC, keep=KEEP_RECENT, log=None):
    """保留最近 ``keep`` 个标准临时目录 + 清超过 ``max_age`` 的；返回清理数。

    只处理**符合标准命名**的目录（``<场景>-<时间戳>-<随机>``）；不符合的
    （如 ``<APP_ID>-update-*`` 更新暂存）原样跳过，交给 update_helper 自己的清扫。
    **保留计数只数符合标准命名的条目**；删除失败要留证据行（不能静默）。
    """
    root = temp_root()
    if not root.is_dir():
        return 0
    try:
        all_entries = sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return 0
    entries = []
    for entry in all_entries:
        try:
            if not entry.is_dir():
                continue
            if is_managed_staging(entry):
                continue   # 打了标记的 update 暂存：豁免（只认标记）
            if entry.name == CRASH_DIR_NAME:
                # 崩溃日志兜底目录（%TEMP%\<APP_ID>\crash\）：**显式豁免**——它装的是
                # 「首选不可写时」的崩溃证据，被 sweep 删掉就与「保留证据」直接矛盾。
                # 不依赖命名规则（``crash`` 恰好不符合标准命名，但那是隐式的、脆弱的：
                # 命名规则一改就会误删证据）。
                continue
            if not _ENTRY_RE.match(entry.name):
                if _prefix_only(entry, entry.name):
                    _emit(log, "[temp_kit][WARN] %s matches <APP_ID>-update* but has no marker - "
                           "treating as a normal residue" % entry.name)
                continue   # 非标准命名（旧残留等）不参与计数
            entries.append(entry)
        except OSError:
            continue
    removed = 0
    now = time.time()
    for index, entry in enumerate(entries):
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        if index < keep and age < max_age:
            continue
        reason = "age>%ds" % max_age if age >= max_age else "beyond keep=%d" % keep
        clear_readonly(entry)
        _drop_log_handlers(entry)
        try:
            shutil.rmtree(entry, ignore_errors=True)
        except Exception:
            pass
        if not entry.exists():
            _LIVE.pop(str(entry), None)
            removed += 1
            _emit(log, "[temp_kit] swept %s (%s)" % (entry.name, reason))
        else:
            _emit(log, "[temp_kit] sweep FAILED (still there): %s (%s)" % (entry.name, reason))
    return removed


def _atexit_sweep():
    """退出钩子：兜住异常退出（未捕获异常 / sys.exit），**并打印证据行**。

    覆盖范围：异常 / ``sys.exit()`` / 正常走到结尾（正常结尾时 ``_LIVE`` 已空，不做事）。
    只清本进程登记的目录（``_LIVE``），不碰别人的、不碰硬崩溃留下的（那个靠下次启动 sweep）。
    **打印而非静默**：静默兜底无法与"本来就干净"区分（判据·临时目录归属 的同一课）。
    清理过的根记入 ``SWEPT``——测试可断言它为空，非空即"有测试中途崩溃过"。
    """
    try:
        pending = [p for p in list(_LIVE) if os.path.exists(p)]
        for path in pending:
            rmtree_cleanup(path)          # 成功即从 _LIVE 注销
        still = [p for p in pending if os.path.exists(p)]
        SWEPT.extend(pending)
        if pending:
            _emit(None, "[temp_kit] exit hook swept %d dir(s) (test crashed?): %s"
                   % (len(pending), pending))
        if still:
            _emit(None, "[temp_kit] exit hook could not remove (real residue): %s" % (still,))
    except Exception as exc:              # 兜底自身绝不能再抛
        _emit(None, "[temp_kit] exit hook failed: %r" % (exc,))


atexit.register(_atexit_sweep)


# ---- 崩溃日志：一件一文件，保留最近 10 份（对齐 Windows WER） ----

def crash_log_dir(base=None):
    """崩溃日志目录：``<base>\\crash\\``（base 默认 LOG_DIR）。"""
    root = Path(base) if base is not None else _log_dir()
    path = root / "crash"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def _write_crash_one(directory, scene, text):
    """往 ``directory`` 写一条崩溃日志；成功返回路径，失败返回 None（**宽捕**，不抛）。

    宽捕是刻意的：兜底要覆盖**任何**写失败（不可写 / 受限 / 路径被文件占位 /
    非 OSError 的异常），否则「首选不可写 → 兜底」这条链会在非 OSError 上断掉。
    """
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        name = "%s-%s-%s.log" % (scene, time.strftime(_TS_FORMAT), _rand6())
        path = directory / name
        path.write_text("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text), encoding="utf-8")
    except Exception:
        return None
    _rotate_crash_logs(directory)
    return path


def write_crash_log(scene, text, directory=None, warn=None):
    """写一条崩溃日志：``<directory>\\<scene>-<时间戳>-<随机>.log``；返回路径或 None。

    首选 ``directory``（默认 ``crash_log_dir()`` = ``<LOG_DIR>\\crash\\``）；**首选不可写时**
    （沙箱 / 受限终端 / 只读安装位）**兜底**到 ``%TEMP%\\<APP_ID>\\crash\\``（工具目录下，
    不是 ``%TEMP%`` 根），并打印警告——``%TEMP%`` 会被清理，兜底落的证据**可能丢**，
    只是「有总比没有强」的最后一道。一件一文件，写完按保留最近 10 份轮转。
    兜底目录**显式排除在 sweep 之外**（``CRASH_DIR_NAME``），不会被四层清理删掉。

    ``warn``：兜底警告回调（默认 print）。
    """
    emit = warn if warn is not None else (lambda msg: print(msg, flush=True))
    target = crash_log_dir() if directory is None else Path(directory)
    path = _write_crash_one(target, scene, text)
    if path is not None:
        return path
    fallback = temp_root() / CRASH_DIR_NAME
    path = _write_crash_one(fallback, scene, text)
    if path is not None:
        emit("[temp_kit][WARN] 用户数据区不可写，崩溃日志落到 %%TEMP%%\\%s\\crash\\"
             "（%%TEMP%% 会被清理，证据可能丢）：首选 %s" % (APP_ID, target))
    return path


def _rotate_crash_logs(directory, keep=CRASH_KEEP):
    try:
        entries = sorted(
            (p for p in directory.iterdir() if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for entry in entries[keep:]:
        try:
            entry.unlink()
        except OSError:
            pass
