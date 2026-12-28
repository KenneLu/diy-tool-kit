# icons —— 图标构建工具

## 定位

构建期图标生成器，根据参数卡提供的 `ICON_ASSET`（手工 png 资产，优先）或 `ICON_DRAW`（代码绘制函数）生成多尺寸 `.ico` 文件与分层状态帧 `resources/icons/<state>/<size>.png`。

## 对外接口

| 名称 | 说明 |
|---|---|
| `base_image()` | 返回 256x256 RGBA 基础图：`ICON_ASSET` 非空时优先加载并缩放，否则调用 `ICON_DRAW(256)` |
| `make_icons(base_dir)` | 生成 `<APP_ID>.ico`（`TRAY_SIZES` 6 档）与 `<APP_ID>-taskbar.ico`（`TASKBAR_SIZES` 15 档），返回两文件路径 |
| `make_state_icons(base_dir)` | 按 `ICON_STATE_ARTISTS` 与固定兜底态 `default` 在 `<base_dir>/resources/icons/<state>/<size>.png` 生成 `STATE_SIZES` 全套状态帧；兼容 1 参 `artist(base256)` 与 2 参尺寸感知 `artist(base256, size)` |
| `draw_tunnel_badge(image, *, fill=..., outline=..., ratio=0.28)` | 在图标副本右下角按当前像素尺寸原生绘制全家桶统一亮黄白边隧道在线角标（16px 清晰锐利不发虚） |
| `tunnel_badge_artist(plain_artist, ...)` | 包装任意无角标状态绘制器为 2 参尺寸感知绘制器，先缩放至目标尺寸再原生叠角标 |
| `state_keys()` | 返回排序后的完整状态键名列表（`ICON_STATE_ARTISTS` 键集并 `{"default"}`） |
| `TRAY_SIZES` / `TASKBAR_SIZES` / `STATE_SIZES` | 托盘 `.ico`（6 档）、任务栏 `.ico`（15 档，覆盖 100%–200% DPI）与运行贴图（16–64 五档）尺寸常量 |

## 接入步骤

1. 在 `src/app_params.py` 配置 `ICON_ASSET` 或 `ICON_DRAW`，以及各运行态绘制表 `ICON_STATE_ARTISTS`（隧道在线态推荐用 `icons.tunnel_badge_artist(plain_artist)` 包装，确保 16px–64px 角标一致清晰）；
2. 构建前运行 `python src/icons.py` 生成 `.ico` 与状态帧，将 `<APP_ID>-taskbar.ico` 传给 PyInstaller `--icon`，将 `resources/` 随 `--add-data` 打入包内；
3. `.gitignore` 排除生成的 `.ico` 文件，避免二进制产物进入提交历史。
