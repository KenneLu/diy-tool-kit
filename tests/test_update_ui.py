# -*- coding: utf-8 -*-
"""update_ui 无窗口隔离单元测试：关闭返回值契约、preparing 状态与文案齐平。"""
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from update_ui import update_ui as uu  # noqa: E402


class _FakeVar:
    def __init__(self, value=""):
        self.value = value

    def set(self, val):
        self.value = val

    def get(self):
        return self.value


class _FakeWidget:
    def __init__(self, *args, **kwargs):
        self.kwargs = dict(kwargs)
        self.props = {}
        self.command = kwargs.get("command")
        self.packed = False

    def pack(self, *args, **kwargs):
        self.packed = True

    def pack_forget(self):
        self.packed = False

    def configure(self, **kwargs):
        self.props.update(kwargs)
        if "command" in kwargs:
            self.command = kwargs["command"]

    def start(self, *_args):
        pass

    def stop(self):
        pass

    def __setitem__(self, k, v):
        self.props[k] = v

    def __getitem__(self, k):
        return self.props.get(k)


class _FakeRoot:
    def __init__(self, *, action_on_error=None, action_on_done=None):
        self.alive = True
        self.protocols = {}
        self.after_cbs = []
        self.buttons = []
        self.vars = []
        self._action_on_error = action_on_error
        self._action_on_done = action_on_done

    def withdraw(self): pass
    def deiconify(self): pass
    def title(self, *_a): pass
    def resizable(self, *_a): pass
    def attributes(self, *_a): pass
    def grab_set(self): pass
    def update_idletasks(self): pass
    def winfo_screenwidth(self): return 1920
    def winfo_screenheight(self): return 1080
    def winfo_reqheight(self): return 220
    def geometry(self, *_a): pass
    def winfo_exists(self): return self.alive

    def protocol(self, name, fn):
        self.protocols[name] = fn

    def after(self, _ms, fn):
        self.after_cbs.append(fn)

    def destroy(self):
        self.alive = False

    def mainloop(self):
        import time
        deadline = time.monotonic() + 5.0
        while self.alive and time.monotonic() < deadline:
            cbs, self.after_cbs = self.after_cbs, []
            for cb in cbs:
                if not self.alive:
                    break
                cb()
            if self.alive:
                # 根据当前按钮可见态触发动作
                if self._action_on_error and any(b.kwargs.get("text") in ("关闭", "Close") and b.packed for b in self.buttons):
                    self._action_on_error(self)
                elif self._action_on_done and any(b.kwargs.get("text") in ("立即更新", "Apply now") and b.packed for b in self.buttons):
                    self._action_on_done(self)
                time.sleep(0.01)


class TestUpdateUI(unittest.TestCase):
    def _run_fake_dialog(self, download_fn, *, lang="zh", on_error=None, on_done=None):
        fake_root = _FakeRoot(action_on_error=on_error, action_on_done=on_done)
        created_vars = []

        def make_var(value=""):
            v = _FakeVar(value)
            created_vars.append(v)
            return v

        def make_btn(*args, **kwargs):
            w = _FakeWidget(*args, **kwargs)
            fake_root.buttons.append(w)
            return w

        fake_tk = mock.MagicMock()
        fake_tk.Tk.return_value = fake_root
        fake_tk.StringVar.side_effect = make_var
        fake_tk.TclError = RuntimeError

        fake_ttk = mock.MagicMock()
        fake_ttk.Frame.side_effect = lambda *a, **k: _FakeWidget(*a, **k)
        fake_ttk.Label.side_effect = lambda *a, **k: _FakeWidget(*a, **k)
        fake_ttk.Progressbar.side_effect = lambda *a, **k: _FakeWidget(*a, **k)
        fake_ttk.Button.side_effect = make_btn

        with mock.patch.object(uu, "tk", fake_tk), mock.patch.object(uu, "ttk", fake_ttk):
            decision = uu.run_download_dialog(download_fn, lang=lang, app_name="TestApp", log=lambda *a: None)
        return decision, created_vars

    def test_close_decision_helper_and_strings_parity(self):
        self.assertEqual(uu._close_decision_for_phase("done"), "later")
        self.assertIsNone(uu._close_decision_for_phase("error"))
        self.assertIsNone(uu._close_decision_for_phase("downloading"))
        self.assertEqual(set(uu.STRINGS["zh"]), set(uu.STRINGS["en"]))
        self.assertEqual(set(uu.CHECK_STRINGS["zh"]), set(uu.CHECK_STRINGS["en"]))

    def test_error_btn_close_returns_none(self):
        def failing_download(_progress):
            raise RuntimeError("network down")

        def click_close(root):
            btn = next(b for b in root.buttons if b.kwargs.get("text") == "关闭")
            btn.command()

        decision, _ = self._run_fake_dialog(failing_download, lang="zh", on_error=click_close)
        self.assertIsNone(decision)

    def test_error_wm_delete_window_returns_none(self):
        def failing_download(_progress):
            raise RuntimeError("network down")

        decision, _ = self._run_fake_dialog(
            failing_download,
            lang="en",
            on_error=lambda root: root.protocols["WM_DELETE_WINDOW"](),
        )
        self.assertIsNone(decision)

    def test_done_wm_delete_returns_later_and_preparing_is_shown(self):
        seen_preparing = []

        def ok_download(progress):
            progress(50, 100)
            progress(100, 100)
            import time
            time.sleep(0.05)

        def on_done(root):
            root.protocols["WM_DELETE_WINDOW"]()

        # 拦截 status_var.set 记录所有状态文案
        orig_set = _FakeVar.set

        def spy_set(self_var, val):
            if val == uu.STRINGS["zh"]["preparing"]:
                seen_preparing.append(val)
            orig_set(self_var, val)

        with mock.patch.object(_FakeVar, "set", spy_set):
            decision, _ = self._run_fake_dialog(ok_download, lang="zh", on_done=on_done)
        self.assertEqual(decision, "later")
        self.assertTrue(seen_preparing, "下载达 100% 时应切换到 preparing 文案")

    def test_done_apply_returns_apply(self):
        def ok_download(progress):
            progress(100, 100)

        def click_apply(root):
            btn = next(b for b in root.buttons if b.kwargs.get("text") == "Apply now")
            btn.command()

        decision, _ = self._run_fake_dialog(ok_download, lang="en", on_done=click_apply)
        self.assertEqual(decision, "apply")

    def test_run_check_flow_single_flight_and_fast_single_toast(self):
        entered = threading.Event()
        release = threading.Event()
        done = threading.Event()
        notifies = []
        dialogs = []
        calls = {"n": 0}

        def slow_check():
            calls["n"] += 1
            entered.set()
            release.wait(timeout=3.0)
            return {"newer": False, "latest": "1.0.0", "error": ""}

        with mock.patch.object(uu, "user_notification_quiet", return_value=False), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": ""}):
            started1 = uu.run_check_flow(
                slow_check, notifies.append, "1.0.0",
                lang="zh", delay=0.0, slow_hint_after=10.0,
                on_dialog=lambda *a: dialogs.append(a),
                on_result=lambda _r: done.set(),
                log=lambda *a: None,
            )
            self.assertTrue(started1)
            self.assertTrue(entered.wait(timeout=2.0))
            started2 = uu.run_check_flow(
                slow_check, notifies.append, "1.0.0",
                lang="zh", delay=0.0, slow_hint_after=10.0,
                on_dialog=lambda *a: dialogs.append(a),
                log=lambda *a: None,
            )
            self.assertFalse(started2, "进行中重复点击须被单飞锁拦截")
            release.set()
            self.assertTrue(done.wait(timeout=3.0))

        self.assertEqual(calls["n"], 1)
        self.assertEqual(dialogs, [], "桌面正常且检查成功时不弹干扰窗")
        self.assertIn(uu.CHECK_STRINGS["zh"]["busy"], notifies)
        self.assertTrue(any("已是最新版本" in m for m in notifies))
        self.assertFalse(any("正在检查更新…" in m for m in notifies), "快速完成不发双气泡")

    def test_run_check_flow_error_and_quiet_dialog_escalation_and_suppression(self):
        # 1) 失败态强制走 on_dialog，且 on_result 必须先于阻塞式 on_dialog 调用（确保托盘先解锁再弹窗）
        done1 = threading.Event()
        events1 = []
        dialogs1 = []
        logs1 = []

        def on_dialog1(t, m, k):
            events1.append(("dialog", k))
            dialogs1.append((t, m, k))
            done1.set()

        with mock.patch.object(uu, "user_notification_quiet", return_value=False), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": ""}):
            uu.run_check_flow(
                lambda: {"newer": False, "latest": "", "error": "HTTP 429", "error_kind": "rate_limit"},
                lambda _m: True,
                "1.0.0",
                lang="zh",
                app_name="DemoApp",
                on_dialog=on_dialog1,
                on_result=lambda _r: events1.append(("on_result", _r.get("error_kind"))),
                log=lambda *a: logs1.append(" ".join(map(str, a))),
            )
            self.assertTrue(done1.wait(timeout=3.0))
        self.assertEqual(len(dialogs1), 1)
        self.assertEqual(dialogs1[0][0], "DemoApp 检查更新")
        self.assertEqual(dialogs1[0][2], "error")
        self.assertIn("HTTP 429", dialogs1[0][1])
        self.assertEqual([e[0] for e in events1], ["on_result", "dialog"], "on_result 须先于阻塞弹窗执行")
        self.assertTrue(any("rate_limit" in x for x in logs1))

        # 2) 成功态遇勿扰（user_notification_quiet=True）或 notify 返回 False 时走弹窗兜底
        done2 = threading.Event()
        dialogs2 = []

        def on_dialog2(t, m, k):
            dialogs2.append((t, m, k))
            done2.set()

        with mock.patch.object(uu, "user_notification_quiet", return_value=True), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": ""}):
            uu.run_check_flow(
                lambda: {"newer": True, "latest": "2.0.0", "error": ""},
                lambda _m: True,
                "1.0.0",
                lang="en",
                app_name="DemoApp",
                on_dialog=on_dialog2,
                on_result=lambda _r: None,
                log=lambda *a: None,
            )
            self.assertTrue(done2.wait(timeout=3.0))
        self.assertEqual(len(dialogs2), 1)
        self.assertEqual(dialogs2[0][2], "newer")

        # 3) DIY_TOOL_NO_DIALOG=1 静默禁窗，且未传 on_dialog 时走 _show_native_dialog
        done3 = threading.Event()
        native_calls = []
        with mock.patch.object(uu, "_show_native_dialog", side_effect=lambda *a, **k: native_calls.append(a)), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": "1"}):
            uu.run_check_flow(
                lambda: {"newer": False, "latest": "", "error": "boom"},
                lambda _m: False,
                "1.0.0",
                on_result=lambda _r: done3.set(),
                log=lambda *a: None,
            )
            self.assertTrue(done3.wait(timeout=3.0))
        self.assertEqual(native_calls, [], "DIY_TOOL_NO_DIALOG=1 时不得弹窗")

        # 等待前一线程释放单飞锁
        deadline = time.monotonic() + 2.0
        while uu._CHECK_FLOW_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)

        done4 = threading.Event()
        with mock.patch.object(
            uu, "_show_native_dialog",
            side_effect=lambda *a, **k: (native_calls.append(a), done4.set()),
        ), mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": ""}):
            uu.run_check_flow(
                lambda: {"newer": False, "latest": "", "error": "boom"},
                lambda _m: True,
                "1.0.0",
                on_result=lambda _r: None,
                log=lambda *a: None,
            )
            self.assertTrue(done4.wait(timeout=3.0))
        self.assertEqual(len(native_calls), 1, "未传 on_dialog 时失败态须走原生兜底")

    def test_run_check_flow_busy_unlocked_slow_hint_and_thread_start_failure(self):
        # 1) busy 通知必须在锁外调用（防回调重入死锁）
        deadline = time.monotonic() + 2.0
        while uu._CHECK_FLOW_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)

        entered = threading.Event()
        release = threading.Event()
        done = threading.Event()
        busy_lock_free = []

        def check_wait():
            entered.set()
            release.wait(timeout=3.0)
            return {"newer": False, "latest": "1.0.0", "error": ""}

        def busy_notify(msg):
            if msg == uu.CHECK_STRINGS["zh"]["busy"]:
                acquired = uu._CHECK_FLOW_LOCK.acquire(blocking=False)
                if acquired:
                    uu._CHECK_FLOW_LOCK.release()
                busy_lock_free.append(acquired)

        with mock.patch.object(uu, "user_notification_quiet", return_value=False), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": "1"}):
            self.assertTrue(uu.run_check_flow(
                check_wait, busy_notify, "1.0.0", slow_hint_after=0.05,
                on_result=lambda _r: done.set(), log=lambda *a: None,
            ))
            self.assertTrue(entered.wait(timeout=2.0))
            self.assertFalse(uu.run_check_flow(check_wait, busy_notify, "1.0.0", log=lambda *a: None))
            time.sleep(0.12)  # 让 slow_hint_after 触发一次
            release.set()
            self.assertTrue(done.wait(timeout=3.0))

        self.assertEqual(busy_lock_free, [True], "notify(busy) 必须在 _CHECK_FLOW_LOCK 外执行")

        # 2) 慢查询触发 checking 后紧跟终态，且绝不在终态之后迟发 checking
        deadline = time.monotonic() + 2.0
        while uu._CHECK_FLOW_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)
        seen = []
        done_slow = threading.Event()
        with mock.patch.object(uu, "user_notification_quiet", return_value=False), \
             mock.patch.dict(os.environ, {"DIY_TOOL_NO_DIALOG": "1"}):
            self.assertTrue(uu.run_check_flow(
                lambda: (time.sleep(0.12), {"newer": False, "latest": "1.0.0", "error": ""})[1],
                seen.append, "1.0.0", slow_hint_after=0.04,
                on_result=lambda _r: done_slow.set(), log=lambda *a: None,
            ))
            self.assertTrue(done_slow.wait(timeout=3.0))
        self.assertEqual(seen[0], uu.CHECK_STRINGS["zh"]["checking"])
        self.assertIn("已是最新版本", seen[-1])

        # 3) Thread.start() 失败时必须复位 _CHECK_FLOW_RUNNING，绝不永久锁死
        deadline = time.monotonic() + 2.0
        while uu._CHECK_FLOW_RUNNING and time.monotonic() < deadline:
            time.sleep(0.01)
        with mock.patch.object(uu.threading.Thread, "start", side_effect=RuntimeError("thread limit")):
            started = uu.run_check_flow(lambda: {}, lambda _m: None, "1.0.0", log=lambda *a: None)
        self.assertFalse(started)
        self.assertFalse(uu._CHECK_FLOW_RUNNING, "线程启动异常后单飞标志须复位")


if __name__ == "__main__":
    unittest.main()
