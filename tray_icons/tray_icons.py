# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tray_icons | TEMPLATE-VER: 1.1.0
"""tray_icons｜托盘状态贴图运行时加载器。

资产由构建期 `icons.make_state_icons` 生成在 `resources/icons/<state>/<size>.png`；
本模块负责线程安全的目录解析、按系统 DPI 档位选帧、`(state, size)` 双键缓存、
去重换图与缺图自动回退 `default`。

目录解析优先级（高 → 低）：
  1. 配置文件显式传入的 `config_icon_dir`；
  2. 安装目录外置资产 `<APP_DIR>/resources/icons`（冻结态为可执行文件同级目录，开发态为仓库根目录）；
  3. 打包内置资产 `<_MEIPASS>/resources/icons`。
"""
import sys
import threading
from pathlib import Path

from PIL import Image

TRAY_FRAMES = (16, 24, 32, 48, 64)

_LOCK = threading.RLock()
_state = {"icon": None, "current": None, "dirs": [], "missed": set(), "cache": {}}


def _repo_root() -> Path:
    """开发态仓库根：向上查找 `main.py` 所在的 `src/` 父目录，找不到则回退当前包父目录。"""
    here = Path(__file__).resolve()
    src_dir = next((p for p in here.parents if (p / "main.py").exists()), None)
    if src_dir is not None:
        return src_dir.parent
    return here.parents[1]


def _app_install_dir() -> Path:
    """程序安装根目录：冻结态为 exe 所在目录，开发态为仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return _repo_root()


def _candidate_dirs(config_icon_dir=None) -> list[Path]:
    """按优先级收集存在的图标根目录并去重。"""
    candidates = []
    if config_icon_dir:
        candidates.append(Path(config_icon_dir))
    candidates.append(_app_install_dir() / "resources" / "icons")
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "resources" / "icons")
    else:
        candidates.append(_repo_root() / "resources" / "icons")

    dirs = []
    seen = set()
    for cand in candidates:
        try:
            key = str(cand.resolve()).lower()
        except OSError:
            key = str(cand).lower()
        if key in seen:
            continue
        if cand.is_dir():
            seen.add(key)
            dirs.append(cand)
    return dirs


def init(config_icon_dir=None):
    """初始化资产查找目录并清空缓存。返回生效目录列表（高优先级在前）。"""
    dirs = _candidate_dirs(config_icon_dir=config_icon_dir)
    with _LOCK:
        _state["dirs"] = dirs
        _state["cache"].clear()
        _state["missed"].clear()
        return list(dirs)


def pick_size(scale_hint=None):
    """按系统 DPI 缩放选择 `TRAY_FRAMES` 中最近的像素档。"""
    if scale_hint is not None:
        scale = scale_hint
    else:
        try:
            import ctypes
            scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:
            scale = 1.0
    want = max(16, int(32 * scale))
    return min(TRAY_FRAMES, key=lambda s: (abs(s - want), s))


def _frame_file(state, size):
    for d in _state["dirs"]:
        f = d / state / f"{size}.png"
        if f.is_file():
            return f
    return None


def get(state, size=None):
    """读取状态帧（带 `(state, size)` 双键缓存；缺图自动回退 `default`，永不抛异常）。"""
    size = size or pick_size()
    key = (state, size)
    with _LOCK:
        if key in _state["cache"]:
            return _state["cache"][key]
        f = _frame_file(state, size)
        if f is None and state != "default":
            if state not in _state["missed"]:
                print("tray_icons: state %r missing, falling back to default" % state)
                _state["missed"].add(state)
            return get("default", size)
        if f is None:
            if "default" not in _state["missed"]:
                print("tray_icons: no default asset found in %s" % _state["dirs"])
                _state["missed"].add("default")
            return Image.new("RGBA", (size, size), (64, 64, 64, 255))
        img = Image.open(f).convert("RGBA")
        _state["cache"][key] = img
        return img


def bind(pystray_icon, initial_state="default"):
    """绑定托盘图标对象并设置初始状态帧。"""
    img = get(initial_state)
    with _LOCK:
        _state["icon"] = pystray_icon
        _state["current"] = initial_state
        if pystray_icon is not None:
            pystray_icon.icon = img


def set_state(state):
    """切换托盘状态图（同状态重复调用直接返回 False，零开销零闪烁）。"""
    with _LOCK:
        if state == _state["current"]:
            return False
        img = get(state)
        _state["current"] = state
        icon = _state["icon"]
        if icon is not None:
            icon.icon = img
        return True
