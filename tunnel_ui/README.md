# tunnel_ui —— 基于 OpenSSH 的统一隧道设置页、主机发现与托盘菜单组件

## 定位与技术路线

与 `tunnel_kit` 配套的统一交互层（对标 `update_helper` + `update_ui`），为全家桶托盘工具提供一致的 SSH 反向隧道可视化管理体验，内置中英双语文案（`zh` / `en`）。

本组件所有主机发现、密钥识别与免密校验均**遵循 OpenSSH 方案**（读取 `~/.ssh/config`、`~/.ssh/` 私钥及 Windows OpenSSH Agent），用户配置一次 OpenSSH 主机后即可在全家桶各工具中一键发现并导入，无需重复手填 IP 与用户名。

## 对外接口

| 符号 | 说明 |
|---|---|
| `TunnelTabFrame(parent, *, tunnel_manager, get_targets, on_save_targets, ...)` | 可直接嵌入任意 `ttk.Notebook` 或滚动表单的隧道管理页：上方 6 列状态总览表 + 快捷工具条（新增 / **发现 SSH 主机…** / 删除 / 立即检测 / 异步扫描密钥与本机私钥/Agent 摘要）；下方紧凑双列内联表单 + 自动连接与巡检间隔策略栏；支持可选 `theme_colors`（及动态 `apply_theme_colors()`）适配深浅主题与可选 `stop_adopted` 停止边界 |
| `run_discover_hosts_dialog(parent, *, tunnel_manager, existing_targets, ...)` | OpenSSH 主机发现与勾选导入弹窗：解析 `~/.ssh/config`（过滤通配段与 Git 托管域名、标出已存在目标），支持并发「测试免密连通性」并自动勾选可直连项，一键导入并可选立即连接 |
| `merge_discovered_targets(existing_targets, selected_candidates, ...)` | 将勾选候选合入现有 `targets` 的去重纯函数 |
| `build_tunnel_menu_items(*, pystray_mod, tunnel_manager, ...)` | 构造全家桶统一的托盘“VM 隧道”子菜单：只读状态摘要、逐条 `●/○` + `🔑` 快捷连断、立即检测、全部连接/断开、启动时自动连接勾选、**发现本机 SSH 主机…**、扫描本机 SSH 密钥、可选巡检间隔单选子菜单（`get_probe_interval=None` 时隐藏，内置 20s–1h 含 10/30 分钟档）与直达设置页入口；支持 `stop_adopted` 透传 |
| `menu_signature_part(tunnel_manager, *, auto_connect, probe_interval)` | 返回可直接并入应用 `_menu_signature()` 的状态签名元组，确保状态、密钥、开关变化即时驱动托盘菜单刷新 |
| `format_tunnel_summary(summary, lang)` / `format_interval(seconds, lang)` | 统一摘要与巡检周期格式化纯函数 |
| `STRINGS` | 内置中英双语词表 |

## 线程与回调契约

1. **单 UI 线程**：所有后台线程动作（含并发免密连通性探测）均通过调用方传入的 `on_ui_post` 封送回唯一 Tk UI 线程，模块内绝不跨线程调用 `.after()`；
2. **不打断编辑**：后台巡检刷新请调用 `TunnelTabFrame.refresh_status_only()`，只更新表格状态列、密钥摘要与提示条，绝不覆盖用户正在表单中编辑的草稿；
3. **pystray 签名安全**：`build_tunnel_menu_items()` 内全部菜单回调均通过闭包工厂严格封装为 2 参 `action(icon, item)` 与 1 参 `checked(item)`，杜绝循环默认参数 lambda 引发的 `ValueError`。
