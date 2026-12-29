# update_ui —— 统一更新交互

## 定位

提供更新检查消息编排（`run_check_flow`）与下载更新模态对话框（`run_download_dialog`）的统一实现与中英双语文案，供所有托盘工具复用。

## 交互流程

1. 点击「检查更新」：`run_check_flow()` 带进程级单飞防重入锁，默认立即在后台线程查询（取消固定 1 秒双气泡节流自杀；仅当查询耗时超过 0.8 秒时补发「正在检查更新…」），查询结束后发单条结果气泡并将结果/错误记入主日志；
   - **分级可见兜底**：遇到限频、鉴权失败或网络错误时强制弹出可见提示（规避 Windows 关闭通知横幅或勿扰模式静默吞气泡）；成功态默认气泡，仅在 Windows 专注助手/勿扰态或 `notify()` 返回失败时兜底弹窗；
   - **线程安全边界**：优先调用可选 `on_dialog(title, message, kind)` 由工具封送回唯一 Tk 主线程；未传回调时安全兜底 Win32 原生 `MessageBoxW`（不触碰 Tk 解释器）；CI/自动化测试可设 `DIY_TOOL_NO_DIALOG=1` 统一静默；
2. 点击「下载并更新」：`run_download_dialog()` 打开模态弹窗，显示「正在下载更新…」与进度条（服务端给出 `Content-Length` 时为确定进度，否则为不确定动画）；
3. 下载字节达到 100% 时切换为「下载完成，正在校验并准备更新…」；
4. 准备完成后标题切换为「更新已下载完成」，出现「立即更新 / 稍后更新」按钮，并说明更新需要退出本软件后才能应用：
   - 立即更新：返回 `"apply"`，调用方退出并拉起待执行替换脚本；
   - 稍后更新或完成态关闭窗口：返回 `"later"`，保留替换脚本在下次退出时执行；
   - 下载失败后点击「关闭」或关闭窗口：返回 `None`；点击「重试」在同窗口重新下载。

## 用法示例

```python
from template import update_ui

def download(progress):
    return update_helper.download_and_prepare(
        latest, APP_DIR, UPDATE_DIR, log=log, progress=progress)

decision = ui_post(lambda: update_ui.run_download_dialog(
    download, lang=i18n.current_lang(), app_name=APP_NAME, log=log))
if decision == "apply":
    # 退出并拉起替换脚本
    ...
elif decision == "later":
    # 保留 pending，下次退出执行
    ...
```

## 线程与超时契约

- 必须在拥有 Tk 的线程调用 `run_download_dialog()`（通过工具 UI 队列封送）；`download(progress)` 在后台线程执行，进度经队列与 `after()` 安全刷新界面；
- 调用方不要给该模态对话框加固定超时：它的返回时机取决于下载大小与用户操作时机，网络超时由 `update_helper` 负责；
- `screenshot_dir=` 仅用于本地视觉验收（自动截两态并关窗），自动化测试与 CI 不传该参数；
- **旧工具升级须知（防双弹窗）**：若工具此前在 `notify` 回调内自建了检查更新失败兜底弹窗（如按计数弹出自有 Tk 提示窗），升级到 `update_ui 1.3.0` 后请改为传入 `on_dialog=` 由模板统一调度，或显式传 `dialog_on_error=False` / `dialog_on_quiet=False`，避免叠弹两张提示窗。

## 对外接口

| 符号 | 说明 |
|---|---|
| `run_check_flow(check, notify, version, *, lang="zh", delay=0.0, slow_hint_after=0.8, on_result=None, on_dialog=None, app_name="", dialog_on_error=True, dialog_on_quiet=True, log=print)` | 后台线程编排检查更新消息流程（单飞防重入、去 1 秒双气泡、勿扰探测、错误/勿扰可见弹窗兜底与主日志记录） |
| `user_notification_quiet()` / `dialogs_suppressed()` | Windows 专注助手/勿扰态只读探测（私有 `shell32`）与 `DIY_TOOL_NO_DIALOG` 静默开关判定 |
| `run_download_dialog(download, *, lang="zh", app_name="", parent=None, log=print, icon=None, screenshot_dir=None)` | 模态下载更新对话框，返回 `"apply"` / `"later"` / `None`；`icon=` 设置窗口标题栏图标 |
| `format_progress(done, total, lang="zh")` | 纯函数进度文案格式化 |
| `STRINGS` / `CHECK_STRINGS` | 中英双语文案字典 |

## 本地视觉验收

在借用模板的工具仓根目录运行：

```bat
python src\template\update_ui\demo.py --lang zh --shots .cache\update-ui
```

该脚本打开模拟下载弹窗并自动保存「下载中」与「已完成」两张截图后关闭窗口，不产生服务或安装目录副作用。
