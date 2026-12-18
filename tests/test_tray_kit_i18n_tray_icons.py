# -*- coding: utf-8 -*-
"""tray_kit、i18n 与 tray_icons 隔离单元测试。"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from i18n import i18n  # noqa: E402
from tray_icons import tray_icons  # noqa: E402
from tray_kit import tray_kit  # noqa: E402


class TestTrayKitI18nTrayIcons(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tit-ut-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_mutex_name_is_valid_accepts_error_access_denied(self):
        fake_k32 = mock.MagicMock()
        fake_k32.CreateMutexW.return_value = 0

        with mock.patch.object(tray_kit.ctypes, "WinDLL", return_value=fake_k32), \
             mock.patch.object(tray_kit.ctypes, "set_last_error"), \
             mock.patch.object(tray_kit.ctypes, "get_last_error", return_value=tray_kit.ERROR_ACCESS_DENIED):
            self.assertTrue(tray_kit.mutex_name_is_valid("my-tool"))

        with mock.patch.object(tray_kit.ctypes, "WinDLL", return_value=fake_k32), \
             mock.patch.object(tray_kit.ctypes, "set_last_error"), \
             mock.patch.object(tray_kit.ctypes, "get_last_error", return_value=123):
            self.assertFalse(tray_kit.mutex_name_is_valid("my-tool"))

    def test_menu_signature_thread_safety_and_deferred_flush(self):
        rebuilds = []
        opened = {"val": True}
        sig = tray_kit.MenuSignature(
            rebuild=lambda: rebuilds.append(1),
            menu_is_open=lambda: opened["val"],
            log=lambda *a: None,
        )
        sig.update(("s1",))
        self.assertEqual(len(rebuilds), 0)
        opened["val"] = False
        sig.flush_deferred()
        self.assertEqual(len(rebuilds), 1)

        errors = []

        def hammer(idx: int):
            try:
                for step in range(40):
                    sig.update((idx, step))
                    sig.flush_deferred()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=hammer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(errors, [])

    def test_show_request_five_piece_flow(self):
        data_dir = self.root / "data"
        req_path = tray_kit.make_show_request_path(data_dir)
        self.assertEqual(req_path, data_dir / "show.request")

        # 写入并清理陈旧请求
        self.assertTrue(tray_kit.request_show_existing(data_dir, log=lambda *a: None))
        self.assertTrue(req_path.is_file())
        self.assertTrue(tray_kit.clear_stale_show_request(data_dir, log=lambda *a: None))
        self.assertFalse(req_path.exists())
        self.assertFalse(tray_kit.clear_stale_show_request(data_dir, log=lambda *a: None))

        # 轮询消费
        events = []
        stop = threading.Event()
        watcher = threading.Thread(
            target=tray_kit.show_watch_loop,
            args=(stop, req_path, lambda: events.append("shown")),
            kwargs={"log": lambda *a: None, "beat": 0.02},
            daemon=True,
        )
        watcher.start()
        try:
            self.assertTrue(tray_kit.request_show_existing(data_dir, log=lambda *a: None))
            deadline = time.monotonic() + 2.0
            while not events and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(events, ["shown"])
            self.assertFalse(req_path.exists())
        finally:
            stop.set()
            watcher.join(timeout=2.0)

    def test_i18n_en_missing_falls_back_to_zh_table(self):
        saved_zh = dict(i18n.TABLES["zh"])
        saved_en = dict(i18n.TABLES["en"])
        saved_lang = i18n.current_lang()
        try:
            i18n.TABLES["zh"]["custom_only_zh"] = "仅中文基准文案"
            i18n.TABLES["en"].pop("custom_only_zh", None)
            i18n.init("en")
            self.assertEqual(i18n.t("custom_only_zh"), "仅中文基准文案")
            self.assertEqual(i18n.t("totally_unknown_key"), "totally_unknown_key")
        finally:
            i18n.TABLES["zh"].clear()
            i18n.TABLES["zh"].update(saved_zh)
            i18n.TABLES["en"].clear()
            i18n.TABLES["en"].update(saved_en)
            i18n.init(saved_lang)

    def test_tray_icons_frozen_prefers_app_dir_over_meipass_and_is_thread_safe(self):
        app_dir = self.root / "install"
        meipass_dir = self.root / "install" / "_internal"
        cfg_dir = self.root / "override_icons"

        for base, color in (
            (app_dir / "resources" / "icons", (0, 200, 0, 255)),
            (meipass_dir / "resources" / "icons", (200, 0, 0, 255)),
            (cfg_dir, (0, 0, 200, 255)),
        ):
            d = base / "default"
            d.mkdir(parents=True, exist_ok=True)
            Image.new("RGBA", (32, 32), color).save(d / "32.png")

        fake_exe = app_dir / "demo.exe"
        fake_exe.write_bytes(b"exe")

        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", str(fake_exe)), \
             mock.patch.object(sys, "_MEIPASS", str(meipass_dir), create=True):
            dirs = tray_icons.init()
            self.assertEqual(dirs[0].resolve(), (app_dir / "resources" / "icons").resolve())
            self.assertEqual(dirs[1].resolve(), (meipass_dir / "resources" / "icons").resolve())
            img = tray_icons.get("default", size=32)
            self.assertEqual(img.getpixel((16, 16)), (0, 200, 0, 255))

            # config_icon_dir 最高优先级
            dirs2 = tray_icons.init(config_icon_dir=cfg_dir)
            self.assertEqual(dirs2[0].resolve(), cfg_dir.resolve())
            img2 = tray_icons.get("default", size=32)
            self.assertEqual(img2.getpixel((16, 16)), (0, 0, 200, 255))

            # 并发读取与切状态
            errors = []
            dummy_icon = mock.MagicMock()
            tray_icons.bind(dummy_icon, "default")

            def reader():
                try:
                    for _ in range(30):
                        tray_icons.get("default", size=32)
                        tray_icons.set_state("default")
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=reader) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
