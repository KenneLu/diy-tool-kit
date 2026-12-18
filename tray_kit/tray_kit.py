# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tray_kit | TEMPLATE-VER: 2.4.0
"""tray_kit｜托盘公共机制：单实例互斥体、重复启动静默移交、`--quit` 退出请求、
令牌掩码、菜单占用探测与线程安全菜单签名重画、退出确认对话框。

纯标准库函数库，不依赖具体工具配置。
"""
import ctypes
import os
import re
import threading
from ctypes import wintypes
from pathlib import Path

ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
_MUTEX_HANDLE = None

def _derive_mutex_name(app_id, mutex_name=None):
    """实际要用的互斥体名（**单一派生口径**，守卫与探针都从这里取）。"""
    return mutex_name if mutex_name is not None else f"Local\\{app_id}-single-instance"

def mutex_name_ok(name):
    """名字**形状**是否合法——纯字符串判定，不碰内核。**守卫与探针共用这一段**。

    规则（单实例·互斥体名合法的根因，全家族只此一份判据）：
      * 必须是**非空字符串**（`None` / `""` / 非 `str` 一律不合法）；
      * 必须以 `Local\\` 起头；
      * 前缀之后**不得再出现反斜杠**——命名内核对象只允许一个分隔符，第二个会让
        `CreateMutexW` 直接失败（err=3），而旧守卫把"创建失败"当成"已有实例"
        ⇒ 双击 exe 永远弹"已在运行"、工具打不开，且构建全绿。
    """
    if not isinstance(name, str) or not name.startswith("Local\\"):
        return False
    rest = name[len("Local\\"):]
    return bool(rest) and "\\" not in rest

def acquire_single_instance(app_id, mutex_name=None, log=print):
    """命名互斥体钉死进程数为 1。返回 False = 已有实例。守卫自身失败时放行。"""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    name = _derive_mutex_name(app_id, mutex_name)
    if not mutex_name_ok(name):
        # 名字非法属于编程错误，但运行期放行避免工具彻底无法启动，由构建冒烟探针拦截
        log(f"single-instance guard: illegal mutex name {name!r}; continuing WITHOUT the guard")
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, name)
        if not handle:
            raise OSError(f"CreateMutexW failed err={ctypes.get_last_error()}")
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle  # 故意持有到进程结束，不能提前关闭
        return True
    except Exception as exc:
        log(f"single-instance guard unavailable ({exc}); continuing")
        return True

def single_instance_free(mutex_name):
    """探测互斥体当前是否空着，**不持有**它（reme-helper 语义，1.0.1 沉淀）。

    诊断参数用它判断「此刻没有别的实例在跑」；自检进程不能顺手占锁，
    否则退出前用户紧接着启动的托盘会以为自己被抢了。名字非法时同样放行（失败方向）。
    """
    if os.name != "nt":
        return True
    if not mutex_name_ok(mutex_name):
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    ctypes.set_last_error(0)
    handle = k32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return True
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    k32.CloseHandle(handle)
    return not already

def mutex_name_is_valid(app_id, mutex_name=None):
    """探针：检查互斥体名形状合法且 Windows 内核接受（供 `--smoke` 使用，不占锁不弹窗）。

    `ERROR_ALREADY_EXISTS`（183）与 `ERROR_ACCESS_DENIED`（5，互斥体已被更高完整性级别的
    常驻实例持有）均证明内核已认可该名称，判定为合法；非 Windows 或内核调用异常时放行。
    """
    if os.name != "nt":
        return True
    name = _derive_mutex_name(app_id, mutex_name)
    if not mutex_name_ok(name):
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if handle:
            k32.CloseHandle(handle)
            return err in (0, ERROR_ALREADY_EXISTS)
        return err == ERROR_ACCESS_DENIED
    except Exception:
        return True

def confirm_quit_dialog(app_name, checkbox_text=None, checked_init=False,
                        parent=None, on_change=None, *, title=None, body_text=None,
                        confirm_text="退出", cancel_text="取消"):
    """退出确认 + 清理勾选对话框。

    形态（家族标准，勿各自发挥）：标题 = title 或 app_name；正文默认「确定退出
    <app_name>？勾选项会记住，下次退出沿用。」（无勾选项时为「确定退出 <app_name>？」）；
    checkbox_text 非空才渲染单个 Checkbutton；退出钮红底 #E5534B flat 在左、
    取消 width=10 在右并持默认焦点；屏幕垂直 1/3 居中；模态 grab_set；
    Esc/关窗 = 取消（不退出）。

    parent：常驻 UI 线程的工具传 tk 父窗口；托盘菜单线程场景传 None（内部建临时
    Tk 根，wait_window 后销毁——对话框生命周期完全属于调用线程）。
    on_change(bool)：勾选状态一变即回调（2026-09-18 用户定：持久化跟随勾选动作，
    不等「退出」点击——点取消也已留存）。调用方在此落盘。

    2.0.2：本函数是纯机制件，**不得硬编码用户可见文案**——启用 i18n 的工具
    经 title/body_text/confirm_text/cancel_text 传入 t() 词条；不传则用中文默认值，
    老调用点行为不变。checkbox_text 为空/None 时不再渲染空勾选框（l-s2t 形态）。
    返回 {"go": bool, "stop_service": bool}；**取消 = {"go": False, ...}，永不返回 None**
    （2.2.1：旧 docstring 写"取消返回 None"，与实现不符——`result` 在函数开头就建成非空
    dict，之后只有 `.update(...)`，因此每条路径上它都为真，`or None` 不可达。消费方若有
    `if choice is None:` 分支（那是 fail-open 落点），**不要因为这句话把返回值改成 None**：
    契约是"永不 None"，取消由 `go=False` 表达）。
    富对话框失败由调用方走降级链（原生 askyesno → 放行且默认不清理），本函数不吞异常。
    """
    import tkinter as tk

    if parent is not None:
        win = tk.Toplevel(parent)
        _temp_root = None
    else:
        _temp_root = tk.Tk()
        _temp_root.withdraw()
        win = tk.Toplevel(_temp_root)
    win.title(title or app_name)
    win.attributes("-topmost", True)
    win.resizable(False, False)
    has_checkbox = bool(checkbox_text)
    result = {"go": False, "stop_service": bool(checked_init) and has_checkbox}

    body = tk.Frame(win)
    body.pack(padx=18, pady=(14, 6))
    if body_text is None:
        body_text = (f"确定退出 {app_name}？勾选项会记住，下次退出沿用。"
                     if has_checkbox else f"确定退出 {app_name}？")
    tk.Label(body, text=body_text, justify="left",
             wraplength=380).pack(anchor="w")
    var = None
    if has_checkbox:
        opts = tk.Frame(win)
        opts.pack(anchor="w", padx=18, pady=(6, 0))
        var = tk.BooleanVar(master=win, value=result["stop_service"])
        _cb_cmd = (lambda: on_change(bool(var.get()))) if on_change else None
        tk.Checkbutton(opts, text=checkbox_text, variable=var,
                       command=_cb_cmd).pack(anchor="w")
    btns = tk.Frame(win)
    btns.pack(pady=(8, 12))

    def confirm():
        result.update(go=True,
                      stop_service=bool(var.get()) if var is not None else False)
        win.destroy()

    def cancel():
        win.destroy()

    quit_btn = tk.Button(btns, text=confirm_text, command=confirm, width=10,
                         bg="#E5534B", fg="#FFFFFF", relief="flat")
    cancel_btn = tk.Button(btns, text=cancel_text, command=cancel, width=10)
    quit_btn.pack(side="left", padx=8)
    cancel_btn.pack(side="left", padx=8)
    cancel_btn.focus_set()
    win.protocol("WM_DELETE_WINDOW", cancel)
    win.bind("<Escape>", lambda _event: cancel())
    win.update_idletasks()
    win.geometry("+%d+%d" % ((win.winfo_screenwidth() - win.winfo_width()) // 2,
                             max(40, (win.winfo_screenheight() - win.winfo_height()) // 3)))
    win.grab_set()
    win.wait_window()
    if _temp_root is not None:
        _temp_root.destroy()
    # 2.2.1：`result` 在此恒为非空 dict（开头建、之后只 `.update`），`or None` 不可达，
    # 删掉它是**行为不变**的（helpers-dev 当场逐路径证过）。契约见 docstring：永不 None。
    return result

def warn_duplicate_instance(app_name, hint="请看任务栏右下角通知区域里的图标。",
                            message=None, title=None):
    """无 console 托盘程序的重复启动提示：print 没人看得见，用弹窗。

    2.0.2：文案可整体经 message/title 传入（i18n 工具传 t() 词条）；
    不传则用中文默认值，老调用点行为不变。
    """
    text = message if message is not None else (
        f"{app_name} 已经在运行了。\n\n{hint}\n本次启动已取消。")
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title or app_name, 0x40)
    except Exception:
        pass

def make_quit_request_path(user_data_dir):
    """`--quit` 的退出请求文件路径（测试实例须使用重定向后的独立数据区）。"""
    return Path(user_data_dir) / "quit.request"

def quit_watch_loop(stop_event, quit_request_path, on_quit, log=print, beat=1.0):
    """按固定节拍监视退出请求文件；发现后先删除再回调 `on_quit`。"""
    path = Path(quit_request_path)
    while not stop_event.wait(beat):
        try:
            if not path.exists():
                continue
            path.unlink()
        except OSError as exc:
            log(f"quit request unreadable: {exc}")
            continue
        log("quit requested via --quit")
        on_quit()
        return

def make_show_request_path(user_data_dir):
    """重复启动静默移交请求文件路径（`<user_data_dir>/show.request`）。"""
    return Path(user_data_dir) / "show.request"

def request_show_existing(user_data_dir, payload="", log=print) -> bool:
    """由第二实例写入 `show.request`，通知常驻主实例前置窗口或弹出托盘提示。

    写入失败只记日志不抛异常，避免阻断第二实例静默退出。
    """
    path = make_show_request_path(user_data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        content = str(payload) if payload else f"pid={os.getpid()}\n"
        path.write_text(content, encoding="utf-8")
        return True
    except OSError as exc:
        log(f"show request write failed: {exc}")
        return False

def clear_stale_show_request(user_data_dir, log=print) -> bool:
    """主实例拿到单实例互斥体后清理上次异常退出遗留的陈旧 `show.request`。"""
    path = make_show_request_path(user_data_dir)
    try:
        if not path.exists():
            return False
        path.unlink()
        return True
    except OSError as exc:
        log(f"stale show request cleanup failed: {exc}")
        return False

def consume_show_request(show_request_path, on_show, log=print) -> bool:
    """单次检查并消费 `show.request`：先删文件再调用 `on_show()`，异常不中断轮询。"""
    path = Path(show_request_path)
    try:
        if not path.exists():
            return False
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        log(f"show request unreadable: {exc}")
        return False
    try:
        on_show()
    except Exception as exc:  # noqa: BLE001
        log(f"show request handler failed: {exc}")
    return True

def show_watch_loop(stop_event, show_request_path, on_show, log=print, beat=1.0):
    """按固定节拍轮询消费重复启动移交请求，直到 `stop_event` 置位。"""
    path = Path(show_request_path)
    while not stop_event.wait(beat):
        consume_show_request(path, on_show, log=log)

def mask_token(url, keep="••••••"):
    """菜单展示用 token 全掩码——知道有 token 但看不到内容；完整地址走「复制面板地址」。"""
    if not url:
        return url
    return re.sub(r"([?&])token=[^&]*", lambda m: m.group(1) + "token=" + keep, url)

_GUI_INMENUMODE = 0x00000004

def menu_is_open():
    """系统弹出菜单是否正开着（MenuSignature 的配套探测器，2.3.0 下沉）。

    菜单开着时重建菜单会把它销毁重造（pystray 的 update_menu 是
    DestroyMenu + CreatePopupMenu），表现就是"右键菜单滑着滑着突然失焦"——
    MenuSignature 据此推迟重建，本函数就是那个"先问一句"。

    探测：菜单模态标记 GUI_INMENUMODE 挂在**调用 TrackPopupMenu 的那个线程**上
    （托盘窗口不会因此变成前台窗口，实测过），所以遍历本进程线程去问；再以
    「前台窗口是系统菜单类 #32768」兜底。探测失败当没开着（宁可多重建一次，
    也不能因为探测失败就永远不重建）。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class GUITHREADINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                        ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                        ("rcCaret", wintypes.RECT)]

        user32 = ctypes.windll.user32
        for thread in threading.enumerate():
            tid = getattr(thread, "native_id", None)
            if not tid:
                continue
            info = GUITHREADINFO()
            info.cbSize = ctypes.sizeof(GUITHREADINFO)
            if not user32.GetGUIThreadInfo(int(tid), ctypes.byref(info)):
                continue
            if info.flags & _GUI_INMENUMODE:
                return True
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            name = ctypes.create_unicode_buffer(32)
            user32.GetClassNameW(hwnd, name, 32)
            if name.value == "#32768":
                return True
        return False
    except Exception:
        return False

class MenuSignature:
    """线程安全的托盘菜单签名重画器。

    将菜单可见状态提炼为签名元组：仅当签名变化且当前无弹出菜单展开时触发 `rebuild()`；
    菜单展开期间标记为待补画，由定时刷新循环调用 `flush_deferred()` 补画。
    内部用 `threading.RLock` 保护状态对比，锁外执行 `rebuild()` 防止回调重入死锁。
    """

    def __init__(self, rebuild, menu_is_open=lambda: False, log=print):
        self.rebuild = rebuild
        self.menu_is_open = menu_is_open
        self.log = log
        self._lock = threading.RLock()
        self._last = None
        self._dirty = False

    def update(self, signature):
        with self._lock:
            if signature == self._last:
                return
            self._last = signature
            if self.menu_is_open():
                self._dirty = True
                return
            self._dirty = False
        try:
            self.rebuild()
        except Exception as exc:
            self.log(f"menu rebuild failed: {exc}")

    def flush_deferred(self):
        """菜单关闭后补上被推迟的重画。"""
        with self._lock:
            if not self._dirty or self.menu_is_open():
                return
            self._dirty = False
        try:
            self.rebuild()
        except Exception as exc:
            self.log(f"deferred menu rebuild failed: {exc}")
