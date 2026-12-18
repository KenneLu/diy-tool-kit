# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: paths | TEMPLATE-VER: 1.2.0
"""paths｜路径与数据区。

四个目录职责分明：APP_DIR 程序本体；RUN_DIR 当前运行目录；
USER_DATA_DIR 用户数据（配置、日志与更新暂存）；INSTALL_DIR 稳定安装位。
数据根目录可通过 `<APP_ID 派生>_DATA_DIR` 环境变量整体重定向，
配置文件可通过 `<APP_ID 派生>_CONFIG` 环境变量单独指定，
用于测试与工具链实例与常驻实例完全隔离。

`hold_exe_delete_guard()` 在启动早期对当前 exe 持有不含 `FILE_SHARE_DELETE`
的内核句柄，使误删或改名运行中实例目录的操作立即失败而非静默掏空目录。
"""
import os
import shutil
import sys
from pathlib import Path

try:
    from template.appconfig import APP_ID
except ImportError:
    from appconfig import APP_ID


def _env_str(name: str) -> str:
    """读取并去除环境变量首尾空白，纯空白视为未设置。"""
    return (os.environ.get(name) or "").strip()


if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    # 开发态：向上定位 main.py 所在的 src/ 目录，其父级作为仓库根目录
    _here = Path(__file__).resolve()
    _src_dir = next((p for p in _here.parents if (p / "main.py").exists()), _here.parents[1])
    APP_DIR = _src_dir.parent
RUN_DIR = APP_DIR

_DATA_ROOT = Path(
    _env_str("LOCALAPPDATA") or _env_str("XDG_DATA_HOME") or Path.home() / ".local/share"
)
# 环境变量前缀：连字符转下划线（如 dsh-helper -> DSH_HELPER）
_ENV_PREFIX = APP_ID.upper().replace("-", "_")
_DATA_DIR_OVERRIDE = _env_str(f"{_ENV_PREFIX}_DATA_DIR")
USER_DATA_DIR = Path(_DATA_DIR_OVERRIDE or _DATA_ROOT) / APP_ID

_CONFIG_OVERRIDE = _env_str(f"{_ENV_PREFIX}_CONFIG")
CONFIG_PATH = (Path(_CONFIG_OVERRIDE).expanduser() if _CONFIG_OVERRIDE
               else USER_DATA_DIR / "config.json")
LEGACY_CONFIG_PATH = APP_DIR / "config.json"   # exe 同级出厂种子配置，仅首次播种时读取

LOG_DIR = USER_DATA_DIR / "logs"
LOG_PATH = LOG_DIR / (APP_ID + ".log")
UPDATE_DIR = USER_DATA_DIR / "update"

INSTALL_DIR = USER_DATA_DIR / "app"
INSTALL_EXE = INSTALL_DIR / f"{APP_ID}.exe"

def is_stable_install():
    """当前 exe 是否就是稳定安装位里的那个（更新器安装的正式实例）。"""
    try:
        return Path(sys.executable).resolve() == INSTALL_EXE.resolve()
    except OSError:
        return False

def ensure_user_dirs():
    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

def _unique_pre_logs_dst(new_dir: Path, entry: Path) -> Path:
    """目标目录已有同名文件时，按 `.pre-logs`、`.pre-logs-2` 依次寻找空位，避免覆写或永久跳过。"""
    dst = new_dir / f"{entry.stem}.pre-logs{entry.suffix}"
    if not dst.exists():
        return dst
    index = 2
    while True:
        cand = new_dir / f"{entry.stem}.pre-logs-{index}{entry.suffix}"
        if not cand.exists():
            return cand
        index += 1


def migrate_log_dir(log=None):
    """将旧 `log/` 中的历史日志迁移到 `logs/`（幂等、保持原文件名与时间戳）。

    规则：
    * 直接移动文件以保留原时间戳；
    * 目标已存在同名文件时不覆盖，依次改名为 `<name>.pre-logs<suffix>`、`<name>.pre-logs-2<suffix>` 等；
    * 被活实例占用而无法移动的文件跳过留待下次，不阻断启动；
    * 旧目录搬空后自动删除。

    `log` 为可选日志回调，传入时记录迁移结果。
    """
    old = USER_DATA_DIR / "log"
    new = USER_DATA_DIR / "logs"
    if not old.is_dir():
        return 0
    try:
        new.mkdir(parents=True, exist_ok=True)
        entries = list(old.iterdir())
    except OSError:
        return 0
    moved = 0
    for entry in entries:
        dst = new / entry.name
        if dst.exists():
            dst = _unique_pre_logs_dst(new, entry)
        try:
            shutil.move(str(entry), str(dst))
            moved += 1
        except OSError as exc:
            if log is not None:
                log(f"log dir migrate skipped {entry.name}: {exc}")
    try:
        old.rmdir()
    except OSError:
        pass
    if moved and log is not None:
        log(f"log dir migrated: {moved} file(s) from log/ to logs/")
    return moved


def seed_config():
    """首次运行（数据区还没有 config.json）时，从旧位置迁移一份作初始配置。"""
    ensure_user_dirs()
    migrate_log_dir()   # 旧 log\ -> logs\（一次性；import 期跑，静默）
    if CONFIG_PATH.exists():
        return CONFIG_PATH
    try:
        if LEGACY_CONFIG_PATH.exists():
            shutil.copyfile(LEGACY_CONFIG_PATH, CONFIG_PATH)
    except OSError:
        pass
    return CONFIG_PATH

_NO_DELETE_HANDLE = None   # 活实例对自己 exe 的"拒绝删除"句柄；**故意不关**：寿命 = 进程寿命

def hold_no_delete(path):
    """以**不含 `FILE_SHARE_DELETE`** 的方式打开 `path`，成功返回内核句柄，失败返回 `None`。

    exe-delete-guard 的原语："活实例不可被删除"由**内核**保证，不由纪律保证。持有它时
    `unlink` / `rmtree(<父目录>)` / `rename(<父目录>)` 全部失败——helpers-dev 本机实测：
    `unlink` = winerror 32、`rmtree(release 目录)` 同、`rename(父目录)` = winerror 5；
    无句柄的对照组 `unlink` 成功。

    **为什么值得有**：删除方（构建脚本 / 手工 `rm -r` / 未来的 `--clean`）会**大声失败**，
    而不是"静默把正在运行的实例目录掏空"——后者正是 2026-09-19 那次事故的形态
    （实例仍在其中运行时，`release\\<工具>-<版本>\\` 被掏空）。
    """
    try:
        import ctypes
        GENERIC_READ = 0x80000000
        FILE_SHARE_READ, FILE_SHARE_WRITE = 0x1, 0x2     # 故意**不给** FILE_SHARE_DELETE
        OPEN_EXISTING = 3
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        h = k32.CreateFileW(str(path), GENERIC_READ,
                            FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
        if not h or h == ctypes.c_void_p(-1).value:
            return None
        return h
    except Exception:
        return None

def hold_exe_delete_guard(log=print):
    """启动早期调用一次：对本实例 exe 持不含 `FILE_SHARE_DELETE` 的内核句柄，防止运行目录被删除或改名。返回是否持有。

    约束：
      * 在进程启动早期、托盘或窗口创建之前调用；
      * 句柄持有到进程结束（不主动关闭）；
      * 获取失败只记录日志并放行，不阻断启动；
      * 非冻结开发态自动跳过（避免锁定解释器 `python.exe`）。
    """
    global _NO_DELETE_HANDLE
    if _NO_DELETE_HANDLE is not None:
        return True
    if not getattr(sys, "frozen", False):
        log("exe delete-guard: dev mode - skipped (a handle on python.exe protects nothing)")
        return False
    h = hold_no_delete(sys.executable)
    if h is None:
        log("exe delete-guard: cannot take a handle - continuing WITHOUT it (fail-open)")
        return False
    _NO_DELETE_HANDLE = h
    return True
