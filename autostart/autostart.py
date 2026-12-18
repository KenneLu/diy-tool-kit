# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: autostart | TEMPLATE-VER: 1.3.0
"""autostart｜开机自启三件套（HKCU Run 用户级自启）。

支持两种可执行路径策略（由 `AUTOSTART_TARGET` 或显式 `target` 参数指定）：
  * `"stable"`：优先指向稳定安装位 `INSTALL_EXE`，不存在时回退当前运行中的 exe；
  * `"runtime"`：始终指向当前运行中的 exe（用于就地更新的运行目录形态）。

`migrate_autostart()` 在打包态启动时做自愈：仅在注册表已有条目且值与当前目标命令行
不一致或目标失效时重写，条目不存在时不自动新建，非冻结开发态不触碰注册表。
"""
import os
import re
import sys
import winreg

try:
    from template import appconfig as _appconfig
except ImportError:
    import appconfig as _appconfig

AUTOSTART_KEY = _appconfig.AUTOSTART_KEY

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALID_TARGETS = ("stable", "runtime")


def _resolve_target(target=None) -> str:
    """按「显式参数 → appconfig.AUTOSTART_TARGET → 'stable'」解析自启目标策略。"""
    resolved = target if target is not None else getattr(_appconfig, "AUTOSTART_TARGET", "stable")
    if not resolved:
        resolved = "stable"
    if resolved not in _VALID_TARGETS:
        raise ValueError(f"unsupported autostart target: {resolved!r} (expected 'stable' or 'runtime')")
    return resolved


def _load_install_paths():
    try:
        from template.paths import INSTALL_EXE, is_stable_install
    except ImportError:
        from paths import INSTALL_EXE, is_stable_install
    return INSTALL_EXE, is_stable_install


def get_autostart_cmd(target=None):
    """构造写入 HKCU Run 的完整启动命令行。

    `target` 为 `None` 时读取 `appconfig.AUTOSTART_TARGET`（默认 `"stable"`）：
    - `"stable"`：打包态优先指向稳定安装位 `INSTALL_EXE`，不存在时退回当前 exe；
    - `"runtime"`：打包态始终指向当前运行中的 exe。
    非冻结开发态统一使用 `pythonw.exe`（不存在则用 `sys.executable`）+ 入口脚本路径。
    """
    resolved = _resolve_target(target)
    if getattr(sys, "frozen", False):
        if resolved == "runtime":
            return '"%s"' % os.path.abspath(sys.executable)
        install_exe, is_stable_install = _load_install_paths()
        if is_stable_install() or install_exe.exists():
            return '"%s"' % str(install_exe)
        return '"%s"' % os.path.abspath(sys.executable)
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    script = os.path.abspath(sys.argv[0])
    if os.path.exists(pythonw):
        return '"%s" "%s"' % (pythonw, script)
    return '"%s" "%s"' % (sys.executable, script)

def is_autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, AUTOSTART_KEY)
            return True
    except (FileNotFoundError, OSError):
        return False

def set_autostart(enabled, target=None):
    """写入或删除 HKCU Run 自启项，`target` 透传给 `get_autostart_cmd()`。"""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if enabled:
            winreg.SetValueEx(k, AUTOSTART_KEY, 0, winreg.REG_SZ, get_autostart_cmd(target=target))
        else:
            try:
                winreg.DeleteValue(k, AUTOSTART_KEY)
            except FileNotFoundError:
                pass

_QUOTED = re.compile(r'"([^"]*)"')

def _cmd_targets(cmd):
    """从 Run 键存的**整条命令行**里取出全部路径 token。

    注册值有两种形态：`"C:\\...\\app.exe"`（打包态，1 个 token）与
    `"C:\\...\\pythonw.exe" "C:\\...\\main.py"`（源码态，2 个 token）。

    旧实现用 `value.strip('"')` 判存在：对打包态成立，对源码态得到
    `...pythonw.exe" "...main.py` 这种**不可能存在**的路径 —— 于是只要注册命令行
    与当前命令行有一丁点不同（入口脚本改名/挪位/换路径大小写），就每次都判
    "目标已消失"并白写一次注册表。这里按命令行规则取所有**带引号**的 token
    （没有引号时取第一个空白分隔 token）。

    口径：`get_autostart_cmd()` 自己给每个路径都加引号，所以引号内的就是路径；
    手改过的无引号值会被判成"需要重写"，而我们重写出来的正是带引号的规范形态——
    这是修复而不是破坏。
    """
    quoted = _QUOTED.findall(cmd)
    if quoted:
        return quoted
    return cmd.strip().split()[:1]

def _cmd_alive(cmd):
    """整条命令行的**每一个**路径 token 都存在，才算"这个自启项活着"。

    只看第一个 token 会漏掉源码态的"解释器还在、入口脚本没了"——那时 Run 项
    看起来是指向一个存在文件的，实则开机什么都不会发生。
    """
    targets = _cmd_targets(cmd)
    return bool(targets) and all(os.path.exists(t) for t in targets)

def migrate_autostart(log=print, target=None):
    """打包态启动自愈：当已有 Run 条目指向失效或非当前目标命令行时，自动重写为当前值。

    行为边界：
    1. 非冻结开发态只记录日志，不触碰注册表，防止源码运行或测试脚本改写自启键；
    2. 条目不存在时不自动创建，尊重用户关闭自启的选择，并区分不存在与读取失败分别记日志；
    3. 仅当注册值等于目标命令行且目标路径均存在时保持不动，否则按 `target` 重写并复查。
    """
    if not getattr(sys, "frozen", False):
        log("autostart migrate: dev run (not frozen) - registry untouched")
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            value, _ = winreg.QueryValueEx(k, AUTOSTART_KEY)
    except FileNotFoundError:
        log("autostart migrate: %s has no Run entry - not creating one" % AUTOSTART_KEY)
        return
    except OSError as e:
        log("autostart migrate: cannot read Run entry: %s" % e)
        return

    wanted = get_autostart_cmd(target=target)
    if value == wanted and _cmd_alive(value):
        return

    try:
        set_autostart(True, target=target)
    except OSError as e:
        log("autostart migrate: rewrite failed: %s" % e)
        return
    if _cmd_alive(wanted):
        log("autostart migrated: %s -> %s" % (value, wanted))
    else:
        log("autostart migrate: %s is gone and its replacement %s is missing too"
            % (value, wanted))
