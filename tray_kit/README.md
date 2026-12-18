# tray_kit —— 托盘机制公共组件

## 定位

纯标准库托盘基础设施，提供单实例互斥体、重复启动静默移交、`--quit` 退出请求轮询、URL 令牌掩码、菜单占用探测、线程安全菜单签名重画与退出确认对话框。

## 对外接口

| 名称 | 说明 |
|---|---|
| `acquire_single_instance(app_id, mutex_name=None, log=print)` | 命名互斥体单实例守卫；遇非法名或内核异常时记日志放行，避免工具无法启动 |
| `mutex_name_ok(name)` | 纯字符串校验：非空、以 `Local\` 起头、后续不再含反斜杠 |
| `mutex_name_is_valid(app_id, mutex_name=None)` | 冒烟探针：不占锁不弹窗；`ERROR_ALREADY_EXISTS`（183）与跨完整性级别 `ERROR_ACCESS_DENIED`（5）均视为合法名称 |
| `single_instance_free(mutex_name)` | 诊断探测互斥体此刻是否未被占用（不持有） |
| `make_show_request_path(user_data_dir)` | 返回重复启动静默移交请求文件路径 `<user_data_dir>/show.request` |
| `request_show_existing(user_data_dir, payload="", log=print)` | 第二实例写入 `show.request`，通知主实例前置窗口或发托盘气泡，随后静默退出 |
| `clear_stale_show_request(user_data_dir, log=print)` | 主实例获取单实例锁后清理上次异常退出残留的 `show.request` |
| `consume_show_request(show_request_path, on_show, log=print)` | 单次检查、删除并回调 `on_show()` |
| `show_watch_loop(stop_event, show_request_path, on_show, log=print, beat=1.0)` | 定时轮询消费重复启动移交请求 |
| `make_quit_request_path(user_data_dir)` / `quit_watch_loop(...)` | `--quit` 请求文件路径与轮询消费者，走与托盘退出一致的清理流程 |
| `confirm_quit_dialog(app_name, checkbox_text=None, checked_init=False, parent=None, on_change=None, *, title=None, body_text=None, confirm_text="退出", cancel_text="取消")` | 退出确认对话框，始终返回 `{"go": bool, "stop_service": bool}`（取消为 `go=False`，不返回 `None`）；文案全部可传入 `i18n.t()` 词条 |
| `warn_duplicate_instance(app_name, hint=…, message=None, title=None)` | 重复启动模态提示框（默认推荐改用 `show.request` 静默移交） |
| `mask_token(url, keep="••••••")` | 对面板展示地址中的 `token=` 查询参数做掩码处理 |
| `menu_is_open()` | 探测本进程弹出菜单是否处于展开状态（`GUI_INMENUMODE` + `#32768` 兜底） |
| `MenuSignature(rebuild, menu_is_open=…, log=print)` | 线程安全签名重画器（`RLock` 保护状态对比，锁外执行 `rebuild`）：签名变化才重建，菜单展开时延迟到 `flush_deferred()` 补画 |

## 推荐启动接线顺序

1. `main()` 在处理 `--quit` / `--smoke` 之后调用 `acquire_single_instance()`；返回 `False` 时调用 `request_show_existing(USER_DATA_DIR)` 并返回 `0`；
2. 主实例拿锁成功后调用 `clear_stale_show_request(USER_DATA_DIR)`；
3. 后台启动 `menu_refresh_loop`（调用 `MenuSignature.flush_deferred()`）、`show_watch_loop` 与 `quit_watch_loop`；
4. 所有 `log=` 回调保持可变参数形态（`def log(*parts)`），与 `log_kit` / `update_helper` 保持一致。
