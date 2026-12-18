# update_ui —— 统一更新交互

## 定位

提供更新检查消息编排（`run_check_flow`）与下载更新模态对话框（`run_download_dialog`）的统一实现与中英双语文案，供所有托盘工具复用。

## 交互流程

1. 点击「检查更新」：`run_check_flow()` 立即发送「正在检查更新…」，短暂延迟后在后台线程查询，再发送「已是最新版本 / 发现新版本 / 检查失败」消息；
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
- `screenshot_dir=` 仅用于本地视觉验收（自动截两态并关窗），自动化测试与 CI 不传该参数。

## 对外接口

| 符号 | 说明 |
|---|---|
| `run_check_flow(check, notify, version, *, lang="zh", delay=1.0, on_result=None, log=print)` | 后台线程编排检查更新消息流程 |
| `run_download_dialog(download, *, lang="zh", app_name="", parent=None, log=print, icon=None, screenshot_dir=None)` | 模态下载更新对话框，返回 `"apply"` / `"later"` / `None`；`icon=` 设置窗口标题栏图标 |
| `format_progress(done, total, lang="zh")` | 纯函数进度文案格式化 |
| `STRINGS` / `CHECK_STRINGS` | 中英双语文案字典 |

## 本地视觉验收

在借用模板的工具仓根目录运行：

```bat
python src\template\update_ui\demo.py --lang zh --shots .cache\update-ui
```

该脚本打开模拟下载弹窗并自动保存「下载中」与「已完成」两张截图后关闭窗口，不产生服务或安装目录副作用。
