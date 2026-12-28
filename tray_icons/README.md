# tray_icons —— 托盘状态贴图运行时加载

## 定位

运行时仅负责加载构建期生成的分层状态贴图（`resources/icons/<state>/<size>.png`），内部以 `threading.RLock` 保障多线程安全访问，按系统 DPI 档位选帧并缓存，避免缩放角标模糊偏移。

## 消费方装配

```python
from template.tray_icons import tray_icons

tray_icons.init(config_icon_dir=CFG.get("icon_dir"))
initial_state = compute_initial_tray_state()   # 必须来自当前真实业务状态
icon = pystray.Icon(..., icon=tray_icons.get(initial_state), ...)
tray_icons.bind(icon, initial_state)

# 状态变化处调用（同状态自动去重）
tray_icons.set_state("running")
```

### 初态必须来自当前业务状态

`bind()` 的 `initial_state` 必须按启动时已经探测到的真实业务状态计算，不可硬编码为默认或停止态。启动流程通常在创建托盘之前已完成首次状态刷新与菜单签名记录；若硬编码停止态，接管已运行服务后签名不再变化，会导致图标停留在灰图而菜单显示运行中。

## 对外接口

| 函数 | 说明 |
|---|---|
| `init(config_icon_dir=None)` | 按 `config_icon_dir` > 安装目录 `<APP_DIR>/resources/icons` > 打包内置 `<_MEIPASS>/resources/icons` 优先级解析并去重 |
| `get(state, size=None)` | 取状态帧，带 `(state, size)` 双键缓存；`size` 缺省按 `pick_size()` 选档；缺图回退 `default`，永不抛异常 |
| `pick_size(scale_hint=None)` | 按 `max(16, int(32 * scale))` 匹配 `TRAY_FRAMES` 最近档位 |
| `bind(pystray_icon, initial_state="default")` | 绑定 `pystray.Icon` 并设置初始图标 |
| `set_state(state)` | 线程安全切换托盘状态图，同状态重复调用返回 `False` |

## 与图标构建工具的分工

`icons.make_state_icons` 在构建期生成全部状态帧并随包分发（其中 `*_tunnel` 隧道在线态由 `icons.tunnel_badge_artist` / `draw_tunnel_badge` 在 16px–64px 原分辨率原生叠绘右下角亮黄白边角标）；`tray_icons` 在运行期按档位加载，不携带运行时绘制逻辑。消费方测试应校验状态键集与 `resources/icons/` 目录状态集完全一致。
