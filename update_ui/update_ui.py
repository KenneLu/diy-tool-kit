# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: update_ui | TEMPLATE-VER: 1.3.0
"""update_ui｜统一更新交互：检查更新防重入/抗勿扰反馈 + 下载进度弹窗 → 立即更新 / 稍后更新。

流程（`run_download_dialog` 一次模态完成）：

1. 打开即显示「正在下载更新…」与进度条（服务端给出 `Content-Length` 时为确定进度，
   否则为不确定动画）；下载中实时刷新百分比与已下载字节；
2. 下载字节达到 100% 后切换为「下载完成，正在校验并准备更新…」；
3. 准备完成：进度条满格，标题变为「更新已下载完成」，出现「立即更新 / 稍后更新」按钮，
   并说明更新需要退出本软件后才能应用：
   - 立即更新 → 返回 `"apply"`（调用方走退出路径并拉起 pending 替换脚本）；
   - 稍后更新 / 完成后关窗 → 返回 `"later"`（pending 脚本保留，下次退出时自动执行）；
   - 下载失败后点「关闭」或关窗 → 返回 `None`（不触发应用更新提示）。

线程契约：必须在拥有 Tk 的线程调用（工具通过 UI 队列封送）。`download` 回调在后台线程执行，
对话框用 `after()` 轮询结果队列，Tk 对象不跨线程。

`screenshot_dir=` 仅用于本地视觉验收（自动截「下载中」「已完成」两态并关窗），
自动化测试与 CI 不传该参数，避免产生真实窗口副作用。
"""
import ctypes
from ctypes import wintypes
import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

STRINGS = {
    "zh": {
        "title": "{app} 更新",
        "downloading": "正在下载更新…",
        "preparing": "下载完成，正在校验并准备更新…",
        "downloaded": "更新已下载完成",
        "progress": "{percent}%（{done} / {total}）",
        "progress_unknown": "正在下载更新…（已下载 {done}）",
        "progress_done": "100%",
        "download_hint": "下载完成后可选择「立即更新」或「稍后更新」；更新需要退出本软件后才能应用。",
        "hint": (
            "更新文件已就绪，但需要退出本软件后才能应用。\n"
            "· 点「立即更新」：立即退出软件，自动替换文件并重新启动。\n"
            "· 点「稍后更新」：继续使用当前版本，下次退出软件时自动执行更新。"
        ),
        "apply": "立即更新",
        "later": "稍后更新",
        "close": "关闭",
        "error_title": "下载更新失败",
        "error": "下载更新失败：{detail}",
        "error_hint": "请检查网络连接后重试；若多次失败，可在托盘菜单打开日志目录查看 update.log。",
        "retry": "重试",
        "wait": "下载中，请稍候…",
    },
    "en": {
        "title": "Update {app}",
        "downloading": "Downloading update…",
        "preparing": "Download complete — verifying and preparing the update…",
        "downloaded": "Update downloaded",
        "progress": "{percent}% ({done} / {total})",
        "progress_unknown": "Downloading update… ({done} downloaded)",
        "progress_done": "100%",
        "download_hint": "When the download finishes you can choose Apply now or Later; the update needs the app to quit before it can be applied.",
        "hint": (
            "The update has been downloaded but cannot be applied while this app is running.\n"
            "· Apply now: quit the app immediately; files are replaced and the app restarts.\n"
            "· Later: keep using the current version; the update runs the next time you quit."
        ),
        "apply": "Apply now",
        "later": "Later",
        "close": "Close",
        "error_title": "Update download failed",
        "error": "Update download failed: {detail}",
        "error_hint": "Check your network connection and try again. If it keeps failing, open the log folder from the tray menu and check update.log.",
        "retry": "Retry",
        "wait": "Downloading, please wait…",
    },
}


CHECK_STRINGS = {
    "zh": {
        "checking": "正在检查更新…",
        "busy": "正在检查更新，请稍候…",
        "latest": "已是最新版本（{version}）",
        "newer": "发现新版本 {latest}（当前 {version}），右键菜单可下载更新",
        "failed": "检查更新失败：{error}",
        "dialog_title": "{app} 检查更新",
        "dialog_title_default": "检查更新",
        "error_log_tip": "如需排查详情，可在托盘菜单打开日志目录查看主日志。",
    },
    "en": {
        "checking": "Checking for updates…",
        "busy": "Already checking for updates, please wait…",
        "latest": "Already on the latest version ({version})",
        "newer": "New version {latest} available (current {version}); download it from the right-click menu",
        "failed": "Update check failed: {error}",
        "dialog_title": "{app} Update Check",
        "dialog_title_default": "Update Check",
        "error_log_tip": "For details, open the log folder from the tray menu to check the main log.",
    },
}

_CHECK_FLOW_LOCK = threading.Lock()
_CHECK_FLOW_RUNNING = False
_NATIVE_DIALOG_LOCK = threading.Lock()
_QUNS_ACCEPTS_NOTIFICATIONS = 5


def dialogs_suppressed() -> bool:
    """自动化测试/无头环境统一起用静默开关：`DIY_TOOL_NO_DIALOG=1`。"""
    return os.environ.get("DIY_TOOL_NO_DIALOG", "").strip().lower() in ("1", "true", "yes")


def user_notification_quiet() -> bool:
    """探测 Windows 专注助手/勿扰/全屏演示态（私有 WinDLL + 64 位显式签名，不污染全局 ctypes.windll）。

    返回 True 表示系统通知气泡当前可能被静默拦截；非 Windows 或探测失败按 False 放行。
    """
    if os.name != "nt":
        return False
    try:
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
        shell32.SHQueryUserNotificationState.restype = ctypes.c_long
        state = ctypes.c_int(0)
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr == 0:
            return int(state.value) != _QUNS_ACCEPTS_NOTIFICATIONS
    except Exception:
        pass
    return False


def _show_native_dialog(title: str, message: str, kind: str = "info", log=print) -> bool:
    """后台线程安全的原生 Win32 提示框兜底（绝不触碰 Tk 解释器，带单飞锁与 64 位显式签名）。"""
    if os.name != "nt" or dialogs_suppressed():
        return False
    if not _NATIVE_DIALOG_LOCK.acquire(blocking=False):
        return False
    try:
        u32 = ctypes.WinDLL("user32")
        u32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        u32.MessageBoxW.restype = ctypes.c_int
        icon_flag = 0x30 if kind == "error" else 0x40   # MB_ICONWARNING / MB_ICONINFORMATION
        flags = 0x0 | icon_flag | 0x00010000            # MB_OK | icon | MB_SETFOREGROUND
        u32.MessageBoxW(None, str(message), str(title), flags)
        return True
    except Exception as exc:  # noqa: BLE001
        log("update check native dialog failed:", exc)
        return False
    finally:
        _NATIVE_DIALOG_LOCK.release()


def run_check_flow(check, notify, version, *, lang="zh", delay=0.0, slow_hint_after=0.8,
                   on_result=None, on_dialog=None, app_name="",
                   dialog_on_error=True, dialog_on_quiet=True, log=print):
    """统一「检查更新」消息流程（模板正本 1.3.0，五工具同一套，完全向后兼容旧签名）。

    相比 1.1.0 的核心加固：
    1. 进程级单飞防重入锁：检查进行中再次点击不再并发叠起线程，避免刷爆 GitHub 匿名配额；
    2. 去掉无条件先发“检查中”再硬睡 1 秒的双气泡节流自杀：默认 `delay=0.0` 直查，仅当查询
       耗时超过 `slow_hint_after`（默认 0.8s）时才补发“正在检查更新…”，快速查询只发 1 条结果；
    3. 分级必达反馈：失败/限频/鉴权错误默认经可见弹窗提示（关闭通知横幅时 `SHQueryUserNotificationState`
       仍为 5，纯气泡必被吞）；成功态默认气泡，仅在勿扰态或 `notify()` 显式返回 `False` 时兜底弹窗；
    4. 线程安全边界：优先调用调用方提供的 `on_dialog(title, message, kind)` 封送回唯一 Tk 主线程；
       未提供时安全兜底私有 `MessageBoxW`（不触碰 Tk 解释器）；自动化测试可设 `DIY_TOOL_NO_DIALOG=1` 静默；
    5. 结果与失败摘要统一记入 `log`，便于问题排查。
    """
    global _CHECK_FLOW_RUNNING
    strings = CHECK_STRINGS.get(lang) or CHECK_STRINGS["zh"]

    with _CHECK_FLOW_LOCK:
        if _CHECK_FLOW_RUNNING:
            already_running = True
        else:
            already_running = False
            _CHECK_FLOW_RUNNING = True

    if already_running:
        log("update check skipped: already in progress")
        try:
            notify(strings["busy"])
        except Exception as exc:  # noqa: BLE001
            log("update check notify failed:", exc)
        return False

    def worker():
        global _CHECK_FLOW_RUNNING
        hint_timer = None
        done_event = threading.Event()
        notify_lock = threading.Lock()
        result = {}
        try:
            wait_s = max(0.0, float(delay))
            if wait_s > 0.0:
                with notify_lock:
                    try:
                        notify(strings["checking"])
                    except Exception as exc:  # noqa: BLE001
                        log("update check notify failed:", exc)
                time.sleep(wait_s)
            elif slow_hint_after and float(slow_hint_after) > 0.0:
                def _send_slow_hint():
                    with notify_lock:
                        if done_event.is_set():
                            return
                        try:
                            notify(strings["checking"])
                        except Exception as exc:  # noqa: BLE001
                            log("update check slow-hint notify failed:", exc)

                hint_timer = threading.Timer(float(slow_hint_after), _send_slow_hint)
                hint_timer.daemon = True
                hint_timer.start()

            try:
                result = check() or {}
            except Exception as exc:  # noqa: BLE001
                result = {"newer": False, "latest": "", "error": str(exc), "error_kind": "exception"}
            finally:
                done_event.set()
                if hint_timer is not None:
                    hint_timer.cancel()

            is_error = bool(result.get("error"))
            is_newer = (not is_error) and bool(result.get("newer"))
            if is_error:
                kind = "error"
                message = strings["failed"].format(error=result["error"])
                log(
                    "update check failed:",
                    result.get("error_kind") or "error",
                    result.get("error"),
                )
            elif is_newer:
                kind = "newer"
                message = strings["newer"].format(
                    latest=result.get("latest", ""), version=version
                )
                log("update check found newer:", result.get("latest", ""), "current:", version)
            else:
                kind = "latest"
                message = strings["latest"].format(version=version)
                log("update check ok: latest", version)

            delivered = True
            with notify_lock:
                try:
                    ret = notify(message)
                    if ret is False:
                        delivered = False
                except Exception as exc:  # noqa: BLE001
                    delivered = False
                    log("update check notify failed:", exc)

            # 先回调 on_result（例如刷新托盘解锁「立即更新」菜单），再弹可能阻塞的提示框
            if on_result is not None:
                try:
                    on_result(result)
                except Exception as exc:  # noqa: BLE001
                    log("update check on_result failed:", exc)

            need_dialog = False
            if is_error and dialog_on_error:
                need_dialog = True
            elif dialog_on_quiet and ((not delivered) or user_notification_quiet()):
                need_dialog = True

            if need_dialog and not dialogs_suppressed():
                title = (
                    strings["dialog_title"].format(app=app_name)
                    if app_name
                    else strings["dialog_title_default"]
                )
                dialog_msg = (
                    f"{message}\n\n{strings['error_log_tip']}"
                    if is_error
                    else message
                )
                if on_dialog is not None:
                    try:
                        on_dialog(title, dialog_msg, kind)
                    except Exception as exc:  # noqa: BLE001
                        log("update check on_dialog failed:", exc)
                        _show_native_dialog(title, dialog_msg, kind=kind, log=log)
                else:
                    _show_native_dialog(title, dialog_msg, kind=kind, log=log)
        finally:
            done_event.set()
            if hint_timer is not None:
                hint_timer.cancel()
            with _CHECK_FLOW_LOCK:
                _CHECK_FLOW_RUNNING = False

    try:
        threading.Thread(target=worker, name="update-check", daemon=True).start()
    except Exception as exc:  # noqa: BLE001
        with _CHECK_FLOW_LOCK:
            _CHECK_FLOW_RUNNING = False
        log("update check thread start failed:", exc)
        return False
    return True


def _mb(num):
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "?"
    if num >= 1024 * 1024:
        return "%.1f MB" % (num / (1024 * 1024))
    if num >= 1024:
        return "%.0f KB" % (num / 1024)
    return "%.0f B" % num


def format_progress(done, total, lang="zh"):
    """进度文案（纯函数，便于无 UI 回归断言）。"""
    table = STRINGS.get(lang) or STRINGS["zh"]
    if total and total > 0:
        percent = max(0, min(100, int(done * 100 / total)))
        return table["progress"].format(percent=percent, done=_mb(done), total=_mb(total))
    return table["progress_unknown"].format(done=_mb(done))


def _center(root, width, height):
    root.update_idletasks()
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 3)
    root.geometry("%dx%d+%d+%d" % (width, height, x, y))


def _grab(root, out_dir, name, log):
    """本地视觉验收截图（仅当调用方传了 screenshot_dir）。"""
    try:
        from PIL import ImageGrab
        root.update_idletasks()
        x, y = root.winfo_rootx(), root.winfo_rooty()
        w, h = root.winfo_width(), root.winfo_height()
        img = ImageGrab.grab(bbox=(x - 10, y - 36, x + w + 10, y + h + 10))
        img.save(str(Path(out_dir) / name))
        log("screenshot:", str(Path(out_dir) / name))
    except Exception as exc:  # noqa: BLE001 - 截图失败绝不影响更新流程
        log("screenshot failed:", exc)


def _apply_window_icon(root, icon, log):
    """把弹窗标题栏图标换成各工具自己的图标（.ico 或 .png；失败不影响更新流程）。"""
    if not icon:
        return
    try:
        path = Path(str(icon))
        if path.suffix.lower() == ".ico":
            root.iconbitmap(default=str(path))
        else:
            image = tk.PhotoImage(file=str(path))
            root.iconphoto(True, image)
            root._update_ui_icon_ref = image   # 防 PhotoImage 被回收 → 标题栏空白
    except Exception as exc:  # noqa: BLE001 - 换图标失败绝不影响更新
        log("window icon skipped:", exc)


def _close_decision_for_phase(phase):
    """按对话框阶段决定关闭窗口时的返回值：仅完成态返回 'later'，失败或其他态返回 None。"""
    return "later" if phase == "done" else None


def run_download_dialog(download, *, lang="zh", app_name="", parent=None, log=print,
                        icon=None, screenshot_dir=None):
    """模态更新对话框。返回 ``"apply"`` / ``"later"`` / ``None``（失败或关窗）。

    download(progress) 在后台线程执行；progress(done, total) 由本模块转成进度条。
    ``icon=``：标题栏图标（各工具自己的 .ico/.png；缺省保留 Tk 默认图标）。
    必须在 Tk 线程调用（内部自己 ``mainloop()``，对话框关闭后返回）。

    **调用方不应给本函数加固定超时**：它是模态的，返回时机由用户决定（点按钮或
    关窗），可能很久（下载大包 + 用户离开）。固定业务超时会把「用户还在操作」误判
    成「UI 线程没响应」，让调用方提前退出、对话框成孤儿——用户随后点【立即更新】
    将无人接收（2026-11-05 reme-helper 实测：17.5MB 下载超过 20s 触发误报）。下载
    请求本身的错误由 ``update_helper`` 的 HTTP 超时负责，那一层才是「请求没响应」
    的正确判据；调用方的 UI 封送若要保留超时，必须能区分「用户仍在操作」与
    「UI 线程卡死」（例如心跳），否则宁可不要超时——固定阈值必然误判其一。
    """
    table = STRINGS.get(lang) or STRINGS["zh"]
    shots = Path(screenshot_dir) if screenshot_dir else None
    if shots is not None:
        shots.mkdir(parents=True, exist_ok=True)

    root = tk.Tk() if parent is None else tk.Toplevel(parent)
    root.withdraw()
    root.title(table["title"].format(app=app_name or ""))
    _apply_window_icon(root, icon, log)
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass

    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)
    status_var = tk.StringVar(value=table["downloading"])
    pct_var = tk.StringVar(value="")
    detail_var = tk.StringVar(value=table["download_hint"])

    ttk.Label(frame, textvariable=status_var, font=("Microsoft YaHei UI", 11, "bold"),
              wraplength=470, justify="left").pack(anchor="w")
    bar = ttk.Progressbar(frame, mode="indeterminate", length=470)
    bar.pack(fill="x", pady=(10, 4))
    bar.start(12)
    ttk.Label(frame, textvariable=pct_var, foreground="#555555").pack(anchor="w")
    ttk.Label(frame, textvariable=detail_var, wraplength=470, justify="left",
              foreground="#444444").pack(anchor="w", pady=(10, 0))

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(14, 0))
    btn_apply = ttk.Button(buttons, text=table["apply"])
    btn_later = ttk.Button(buttons, text=table["later"])
    btn_close = ttk.Button(buttons, text=table["close"])
    btn_retry = ttk.Button(buttons, text=table["retry"])

    state = {"phase": "downloading", "decision": None, "determinate": False,
             "shot_running": False, "shot_done": False}
    result_q = queue.Queue()

    def do_apply():
        state["decision"] = "apply"
        root.destroy()

    def do_later():
        if state["decision"] is None:
            state["decision"] = "later"
        root.destroy()

    def do_close():
        state["decision"] = None
        root.destroy()

    btn_apply.configure(command=do_apply)
    btn_later.configure(command=do_later)
    btn_close.configure(command=do_close)

    def show_done_buttons():
        btn_apply.pack(side="left")
        btn_later.pack(side="left", padx=(10, 0))

    def show_error_buttons():
        btn_retry.pack(side="left")
        btn_close.pack(side="left", padx=(10, 0))

    def refit():
        root.update_idletasks()
        root.geometry("%dx%d" % (560, max(250, root.winfo_reqheight() + 20)))

    def on_close():
        if state["phase"] == "downloading":
            status_var.set(table["wait"])
            return
        if _close_decision_for_phase(state["phase"]) == "later":
            do_later()
        else:
            do_close()

    root.protocol("WM_DELETE_WINDOW", on_close)

    def poll():
        if not root.winfo_exists():
            return
        try:
            while True:
                kind, payload = result_q.get_nowait()
                if kind == "progress":
                    done, total = payload
                    if total and total > 0:
                        percent = max(0, min(100, int(done * 100 / total)))
                        if not state["determinate"]:
                            bar.stop()
                            bar.configure(mode="determinate", maximum=100)
                            state["determinate"] = True
                        bar["value"] = percent
                        pct_var.set(format_progress(done, total, lang))
                        if done >= total:
                            status_var.set(table["preparing"])
                    else:
                        pct_var.set(format_progress(done, 0, lang))
                    if (shots is not None and not state["shot_running"]
                            and state["phase"] == "downloading"
                            and (not total or done * 2 >= total)):
                        state["shot_running"] = True
                        _grab(root, shots, "01-downloading.png", log)
                elif kind == "done":
                    state["phase"] = "done"
                    bar.stop()
                    bar.configure(mode="determinate", maximum=100)
                    bar["value"] = 100
                    status_var.set(table["downloaded"])
                    pct_var.set(table["progress_done"])
                    detail_var.set(table["hint"])
                    show_done_buttons()
                    refit()
                    if shots is not None and not state["shot_done"]:
                        state["shot_done"] = True
                        root.after(200, lambda: _grab(root, shots, "02-downloaded.png", log))
                        root.after(1200, do_later)   # 本地视觉验收：截完自动关窗
                elif kind == "error":
                    state["phase"] = "error"
                    bar.stop()
                    bar.configure(mode="determinate", maximum=100)
                    bar["value"] = 0
                    status_var.set(table["error_title"])
                    pct_var.set(table["error"].format(detail=payload))
                    detail_var.set(table["error_hint"])
                    show_error_buttons()
                    refit()
        except queue.Empty:
            pass
        root.after(80, poll)

    def worker():
        try:
            def progress(done, total):
                result_q.put(("progress", (done, total)))
            download(progress)
            result_q.put(("done", None))
        except Exception as exc:  # noqa: BLE001 - 任何失败都要显示在同一个弹窗里
            result_q.put(("error", str(exc)))

    _center(root, 520, 250)
    root.deiconify()
    try:
        root.grab_set()
    except tk.TclError:
        pass
    def start_download():
        state["phase"] = "downloading"
        state["determinate"] = False
        bar.stop()
        bar.configure(mode="indeterminate", maximum=100)
        bar["value"] = 0
        bar.start(12)
        status_var.set(table["downloading"])
        pct_var.set("")
        detail_var.set(table["download_hint"])
        btn_apply.pack_forget()
        btn_later.pack_forget()
        btn_close.pack_forget()
        btn_retry.pack_forget()
        threading.Thread(target=worker, name="update-download", daemon=True).start()

    btn_retry.configure(command=start_download)
    start_download()
    root.after(80, poll)
    if parent is None:
        root.mainloop()
    else:
        # parent=(Toplevel) 时不能 mainloop()（Toplevel 没有这个方法）；wait_window 在
        # 已存在的 Tk 解释器里跑**嵌套事件循环**，同样模态，且不会跟工具的常驻 mainloop 打架。
        root.wait_window(root)
    try:
        root.destroy()
    except tk.TclError:
        pass
    return state["decision"]
