# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: icons | TEMPLATE-VER: 2.2.0
"""icons｜图标构建工具：构建期生成双 .ico 与分层状态帧，仓库不提交二进制 .ico 产物。

图形来源二选一（由工具参数卡 `src/app_params.py` 提供）：
  * `ICON_ASSET`：相对仓库根的手工 png 路径（非 None 时优先）；
  * `ICON_DRAW(size)`：代码绘制函数，返回 `PIL.Image`。

产出两类资产：
  * `<APP_ID>.ico` 与 `<APP_ID>-taskbar.ico`（`make_icons`）；
  * `resources/icons/<state>/<size>.png` 状态帧目录（`make_state_icons`，供 `tray_icons` 运行时加载）。

2.2.0 新增统一右下角隧道在线角标绘制能力（`draw_tunnel_badge`、`tunnel_badge_artist`），
并支持 2 参尺寸感知绘制器 `artist(base256, size)`，在 16px–64px 目标分辨率上原生叠加清晰黄点，
避免 256px 缩放导致的边缘发虚，同时 100% 兼容既有 1 参 `artist(base256)`。
"""
import inspect
import os
from pathlib import Path

from PIL import Image, ImageDraw

_UNSET = object()
APP_ID = _UNSET
ICON_DRAW = _UNSET
ICON_ASSET = _UNSET
ICON_STATE_ARTISTS = _UNSET


def _cfg(name: str):
    """惰性读取 appconfig 参数，避免 app_params -> icon_pipeline -> template.icons -> appconfig 循环导入。"""
    val = globals().get(name, _UNSET)
    if val is not _UNSET:
        return val
    try:
        from template import appconfig as _ac
    except ImportError:
        import appconfig as _ac  # type: ignore[no-redef]
    return getattr(_ac, name, None)

TRAY_SIZES = (16, 24, 32, 48, 64, 256)
# 100%~200% DPI 下外壳真实索取的像素档（reme-helper 同款清单）
TASKBAR_SIZES = (16, 20, 24, 28, 30, 32, 36, 40, 42, 48, 56, 64, 96, 128, 256)
# 状态帧运行档（tray_icons.TRAY_FRAMES 同源；256 档只进 ico 不进贴图目录）
STATE_SIZES = (16, 24, 32, 48, 64)

# 全家桶统一的隧道在线右下角角标配色（高对比亮黄 + 纯白外圈）
TUNNEL_BADGE_FILL = (245, 194, 17, 255)      # #F5C211
TUNNEL_BADGE_OUTLINE = (255, 255, 255, 255)  # #FFFFFF


def draw_tunnel_badge(
    image,
    *,
    fill=TUNNEL_BADGE_FILL,
    outline=TUNNEL_BADGE_OUTLINE,
    ratio: float = 0.28,
):
    """在图标副本右下角按当前像素尺寸原生绘制统一隧道在线黄点角标。

    - 小尺寸（16px/24px）贴近右下角且适当加粗至 5px/7px 直径，配合 1px 纯白外圈，
      避免缩图发虚，确保 Windows 托盘 16px 下一眼可辨；
    - 大尺寸（48px–256px）按 `ratio` 等比绘制并留出微边距，与图标主体保持清晰视觉分离。
    """
    out = image.convert("RGBA").copy()
    size = min(out.width, out.height)
    if size <= 0:
        return out
    d = ImageDraw.Draw(out)
    margin = 0 if size <= 32 else max(1, round(size * 0.015))
    if size <= 24:
        dot = max(5, round(size * 0.30))
    else:
        dot = max(5, round(size * float(ratio)))
    outline_w = 1 if size <= 32 else max(2, round(size * 0.03))
    x1 = out.width - 1 - margin
    y1 = out.height - 1 - margin
    x0 = max(0, x1 - dot)
    y0 = max(0, y1 - dot)
    d.ellipse((x0, y0, x1, y1), fill=fill, outline=outline, width=outline_w)
    return out


def _accepts_size_arg(fn) -> bool:
    """判断状态绘制器是否显式支持 `(base, size)` 两参调用。

    为防 `lambda _base, _st=st: ...` 这类带默认绑定变量的 1 参闭包被误判为 2 参，
    仅当绘制器带有 `_icons_size_aware = True` 标记（如 `tunnel_badge_artist`）
    或拥有 >=2 个必填位置参数时才视为尺寸感知绘制器。
    """
    if not callable(fn):
        return False
    if getattr(fn, "_icons_size_aware", False):
        return True
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    required_positional = 0
    for param in sig.parameters.values():
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            if param.default is inspect.Parameter.empty:
                required_positional += 1
    return required_positional >= 2


def tunnel_badge_artist(
    plain_artist,
    *,
    fill=TUNNEL_BADGE_FILL,
    outline=TUNNEL_BADGE_OUTLINE,
    ratio: float = 0.28,
):
    """包装任意无角标状态绘制器，返回尺寸感知的 `(base, size=256)` 隧道角标绘制器。

    先渲染/缩放到目标 `size`，再在目标分辨率原生调用 `draw_tunnel_badge()`，
    使 16px 托盘帧也保持锐利清晰的黄色圆点与白描边。
    """
    accepts_size = _accepts_size_arg(plain_artist)

    def _artist(base, size: int = 256):
        if callable(plain_artist):
            img = plain_artist(base, size) if accepts_size else plain_artist(base)
        else:
            img = plain_artist
        if img.width != size or img.height != size:
            img = img.resize((size, size), Image.LANCZOS)
        return draw_tunnel_badge(img, fill=fill, outline=outline, ratio=ratio)

    _artist._icons_size_aware = True
    return _artist


def state_keys():
    """状态全集：ICON_STATE_ARTISTS 键集 ∪ {default}。default 恒在（兜底帧）。"""
    keys = set(_cfg("ICON_STATE_ARTISTS") or {})
    keys.add("default")
    return sorted(keys)


def base_image():
    """图形来源二选一：ICON_ASSET 派生（统一 256 基图）优先，否则 ICON_DRAW(256)。"""
    icon_asset = _cfg("ICON_ASSET")
    icon_draw = _cfg("ICON_DRAW")
    if icon_asset:
        asset = Path(icon_asset)
        if not asset.is_absolute():
            # 相对路径按仓库根语义：向上找 main.py 所在的 src/，其父级即仓库根
            # ——与本模块所在深度无关（src/icons.py 与 src/modules/icons/ 都命中）
            _root = next((p for p in Path(__file__).resolve().parents
                          if (p / "main.py").exists()),
                         Path(__file__).resolve().parents[1]).parent
            asset = _root / asset
        img = Image.open(asset).convert("RGBA")
        return img.resize((256, 256), Image.LANCZOS)
    if icon_draw:
        return icon_draw(256)
    raise RuntimeError("appconfig must provide ICON_DRAW or ICON_ASSET ()")


def make_icons(base_dir):
    """在 base_dir 下生成托盘态与任务栏态两个 ico，返回 (托盘, 任务栏) 路径。"""
    app_id = _cfg("APP_ID")
    tray_path = os.path.join(base_dir, f"{app_id}.ico")
    taskbar_path = os.path.join(base_dir, f"{app_id}-taskbar.ico")
    img = base_image()
    img.save(tray_path, sizes=[(s, s) for s in TRAY_SIZES])
    img.save(taskbar_path, sizes=[(s, s) for s in TASKBAR_SIZES])
    return tray_path, taskbar_path


def make_state_icons(base_dir):
    """在 base_dir/resources/icons/ 下生成全套状态帧，返回 {state: [files]}。

    default 态 = base 原图；其余态支持两种绘制器签名：
      * 1 参 `artist(base256)`：绘制 256 基图后按 `STATE_SIZES` 逐档 LANCZOS 缩放；
      * 2 参 `artist(base256, size)`（如 `tunnel_badge_artist`）：逐档原生渲染，
        让小图角标与细节在目标分辨率保持锐利。
    """
    base = base_image()
    artists = _cfg("ICON_STATE_ARTISTS") or {}
    root = Path(base_dir) / "resources" / "icons"
    out = {}
    for state in state_keys():
        art = base if state == "default" else artists.get(state)
        if art is None:
            raise RuntimeError("no artist for state %r (ICON_STATE_ARTISTS)" % state)
        size_aware = _accepts_size_arg(art)
        img_256 = None if size_aware else (art(base) if callable(art) else art)
        files = []
        d = root / state
        d.mkdir(parents=True, exist_ok=True)
        for size in STATE_SIZES:
            f = d / f"{size}.png"
            if size_aware:
                frame = art(base, size)
                if frame.width != size or frame.height != size:
                    frame = frame.resize((size, size), Image.LANCZOS)
            else:
                frame = img_256 if size == 256 else img_256.resize((size, size), Image.LANCZOS)
            frame.save(f)
            files.append(str(f))
        out[state] = files
    return out


if __name__ == "__main__":
    # dev 态 ico 落仓库根：向上找 main.py 所在的 src/，其父级即根（与模块深度无关）
    _src = next((p for p in Path(__file__).resolve().parents if (p / "main.py").exists()), None)
    base = str(_src.parent) if _src else os.getcwd()
    t, k = make_icons(base)
    states = make_state_icons(base)
    print("OK", t, k, "states:", {s: len(v) for s, v in states.items()},
          "exists:", os.path.exists(t), os.path.exists(k))
