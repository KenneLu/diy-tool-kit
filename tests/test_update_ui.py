# -*- coding: utf-8 -*-
"""update_ui 无窗口隔离单元测试：关闭返回值契约、preparing 状态与文案齐平。"""
import sys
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


if __name__ == "__main__":
    unittest.main()
