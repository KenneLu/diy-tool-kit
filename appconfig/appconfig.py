# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: appconfig | TEMPLATE-VER: 2.2.0
"""appconfig｜工具参数区（参数卡机制）。

工具共享库在本文件提供出厂默认值，自身可独立导入。
各工具在借条目录之外自持参数卡 `src/app_params.py`：
运行时 `try: import app_params` 读取并覆盖对应键值；无参数卡时沿用默认值。

业务代码统一通过 `from template.appconfig import APP_ID, ...` 读取参数。

参数卡可覆盖键：
  APP_ID            机器标识（目录名/互斥体/日志名），小写连字符
  APP_NAME          展示名（托盘/弹窗标题），可中文
  VERSION           三段语义化版本号
  REPO_OWNER / REPO_NAME  GitHub 仓库坐标（更新器使用）
  EXE_NAME          打包产物 exe 文件名（更新器替换目标）
  AUTOSTART_KEY     开机自启 HKCU Run 键名；默认跟随覆盖后的 APP_NAME
  AUTOSTART_TARGET  开机自启指向策略："stable"（稳定安装位）或 "runtime"（当前运行目录），默认 "stable"
  UPDATE_PRESERVE_DIRS  在线更新时安装目录内需保留的一级子目录名元组（默认空元组 `()`）；非空时由 `update_helper` 跳过快照、覆写清理与失败回滚
  ICON_DRAW(size) -> PIL.Image   图标绘制函数（以 ICON_DRAW(256) 调用）
  ICON_ASSET        相对仓库根的 png 路径或 None（与 ICON_DRAW 二选一，非 None 时优先）
  ICON_STATE_ARTISTS  dict[状态名, callable(base256)->Image256]；默认 None，图标构建工具消费
"""

# ===================== 出厂默认值（kit 独立可用） =====================
APP_ID = "my-helper"
APP_NAME = "My Helper"
VERSION = "1.0.0"

REPO_OWNER = "your-github-id"
REPO_NAME = "my-helper"
EXE_NAME = "my-helper.exe"

AUTOSTART_KEY = APP_NAME   # 默认跟随 APP_NAME，参数卡可覆盖
AUTOSTART_TARGET = "stable"  # "stable"（稳定安装位）或 "runtime"（当前运行目录）
UPDATE_PRESERVE_DIRS = ()  # 在线更新时安装目录内保留的一级子目录名（默认空，对其余工具零影响）

ICON_ASSET = None          # 手工 png（相对仓库根）；与 ICON_DRAW 二选一，非 None 时优先
ICON_STATE_ARTISTS = None  # 状态绘制器表；工具以参数卡提供，icons 消费


def ICON_DRAW(size):
    """默认图标：圆形占位，返回 PIL.Image。工具应替换成自己的图形。

    与 `icons.py` 的契约：单参 size → Image（参考 local-speak2text 的 draw_mic）。
    """
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((4, 4, size - 4, size - 4), fill=(76, 175, 80, 255))
    return img


# ===================== 参数卡覆盖（工具侧 app_params，可选） =====================
try:
    import app_params as _card
except ImportError:
    _card = None

if _card is not None:
    # 标量 / 对象参数：参数卡有定义则覆盖，否则保留出厂默认值
    APP_ID = getattr(_card, "APP_ID", APP_ID)
    APP_NAME = getattr(_card, "APP_NAME", APP_NAME)
    VERSION = getattr(_card, "VERSION", VERSION)
    REPO_OWNER = getattr(_card, "REPO_OWNER", REPO_OWNER)
    REPO_NAME = getattr(_card, "REPO_NAME", REPO_NAME)
    EXE_NAME = getattr(_card, "EXE_NAME", EXE_NAME)
    ICON_ASSET = getattr(_card, "ICON_ASSET", ICON_ASSET)
    ICON_STATE_ARTISTS = getattr(_card, "ICON_STATE_ARTISTS", ICON_STATE_ARTISTS)

    # ICON_DRAW：参数卡提供绘制函数则覆盖
    if hasattr(_card, "ICON_DRAW"):
        ICON_DRAW = _card.ICON_DRAW

    # AUTOSTART_KEY：参数卡显式给则用之；否则跟随（覆盖后的）APP_NAME
    AUTOSTART_KEY = getattr(_card, "AUTOSTART_KEY", APP_NAME)
    AUTOSTART_TARGET = getattr(_card, "AUTOSTART_TARGET", AUTOSTART_TARGET)
    if hasattr(_card, "UPDATE_PRESERVE_DIRS"):
        _raw_preserve = getattr(_card, "UPDATE_PRESERVE_DIRS")
        if _raw_preserve is None:
            UPDATE_PRESERVE_DIRS = ()
        elif isinstance(_raw_preserve, (str, bytes)):
            raise TypeError("UPDATE_PRESERVE_DIRS must be a sequence of directory names, not a bare string")
        else:
            UPDATE_PRESERVE_DIRS = tuple(_raw_preserve)
        del _raw_preserve

del _card
