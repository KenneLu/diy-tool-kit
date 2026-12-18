# -*- coding: utf-8 -*-
"""temp_kit 隔离单元测试：精确释放目录内日志句柄、重定向与只读清理。"""
import logging
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from temp_kit import temp_kit  # noqa: E402


class TestTempKit(unittest.TestCase):
    def setUp(self):
        self._env_key = temp_kit._scratch_env_name()
        self._old_env = os.environ.get(self._env_key)
        self._sandbox = tempfile.TemporaryDirectory(prefix="tk-ut-")
        self.sandbox_path = Path(self._sandbox.name)
        os.environ[self._env_key] = str(self.sandbox_path / "scratch_base")

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop(self._env_key, None)
        else:
            os.environ[self._env_key] = self._old_env
        self._sandbox.cleanup()

    def test_drop_log_handlers_only_closes_target_dir_and_preserves_external_logger(self):
        ext_dir = self.sandbox_path / "external_appdata" / "logs"
        ext_dir.mkdir(parents=True)
        ext_log = ext_dir / "main.log"

        tmp_dir = temp_kit.scratch_dir("target")
        tmp_log = tmp_dir / "temp.log"

        ext_logger = logging.getLogger("test.temp_kit.external")
        tmp_logger = logging.getLogger("test.temp_kit.temp")
        ext_logger.handlers.clear()
        tmp_logger.handlers.clear()
        ext_logger.setLevel(logging.INFO)
        tmp_logger.setLevel(logging.INFO)
        ext_logger.propagate = False
        tmp_logger.propagate = False

        ext_handler = logging.FileHandler(str(ext_log), encoding="utf-8")
        tmp_handler = logging.FileHandler(str(tmp_log), encoding="utf-8")
        ext_logger.addHandler(ext_handler)
        tmp_logger.addHandler(tmp_handler)
        try:
            ext_logger.info("before-cleanup")
            tmp_logger.info("temp-line")

            self.assertTrue(temp_kit.rmtree_cleanup(tmp_dir))
            self.assertFalse(tmp_dir.exists())
            self.assertEqual(len(tmp_logger.handlers), 0)
            self.assertIn(ext_handler, ext_logger.handlers)

            # 外部主日志器必须仍可正常写入（未被 logging.shutdown 破坏）
            ext_logger.info("after-cleanup")
            ext_handler.flush()
            content = ext_log.read_text(encoding="utf-8")
            self.assertIn("before-cleanup", content)
            self.assertIn("after-cleanup", content)
        finally:
            for h in ext_logger.handlers[:]:
                h.close()
                ext_logger.removeHandler(h)
            for h in tmp_logger.handlers[:]:
                h.close()
                tmp_logger.removeHandler(h)

    def test_gate_entries_follows_scratch_dir_override(self):
        root = temp_kit.temp_root()
        self.assertTrue(str(root).startswith(str(self.sandbox_path / "scratch_base")))
        # 纯空白环境变量应回退到系统默认临时目录而非拼出异常相对路径
        saved = os.environ[self._env_key]
        try:
            os.environ[self._env_key] = "   "
            self.assertEqual(temp_kit.temp_root(), Path(tempfile.gettempdir()) / temp_kit.APP_ID)
        finally:
            os.environ[self._env_key] = saved
        d = temp_kit.scratch_dir("gatecase")
        try:
            entries = temp_kit.gate_entries(warn=lambda _m: None)
            self.assertIn(d.name, entries)
        finally:
            self.assertTrue(temp_kit.rmtree_cleanup(d))
        self.assertNotIn(d.name, temp_kit.gate_entries(warn=lambda _m: None))

    def test_sweep_clears_readonly_and_preserves_crash_and_staging_and_external_log(self):
        ext_dir = self.sandbox_path / "appdata" / "logs"
        ext_dir.mkdir(parents=True)
        ext_log = ext_dir / "app.log"
        ext_logger = logging.getLogger("test.temp_kit.sweep_ext")
        ext_logger.handlers.clear()
        ext_logger.setLevel(logging.INFO)
        ext_logger.propagate = False
        ext_handler = logging.FileHandler(str(ext_log), encoding="utf-8")
        ext_logger.addHandler(ext_handler)

        try:
            root = temp_kit.temp_root()
            old_dir = root / "old-20250101-000000-abc123"
            old_dir.mkdir(parents=True)
            ro_file = old_dir / "readonly.txt"
            ro_file.write_text("locked", encoding="utf-8")
            os.chmod(ro_file, stat.S_IREAD)
            old_ts = time.time() - 48 * 3600
            os.utime(old_dir, (old_ts, old_ts))

            crash_dir = root / temp_kit.CRASH_DIR_NAME
            crash_dir.mkdir(parents=True)
            (crash_dir / "startup-20250101-000000-aaaaaa.log").write_text("evidence", encoding="utf-8")

            staging_dir = root / (temp_kit.APP_ID + "-update-active")
            temp_kit.mark_staging(staging_dir)
            self.assertTrue((staging_dir / temp_kit.STAGING_MARKER).is_file())

            logs = []
            removed = temp_kit.sweep(max_age=24 * 3600, keep=3, log=logs.append)
            self.assertEqual(removed, 1)
            self.assertFalse(old_dir.exists())
            self.assertTrue(crash_dir.is_dir())
            self.assertTrue(staging_dir.is_dir())

            # 外部主日志仍健在
            ext_logger.info("still-alive-after-sweep")
            ext_handler.flush()
            self.assertIn("still-alive-after-sweep", ext_log.read_text(encoding="utf-8"))
        finally:
            for h in ext_logger.handlers[:]:
                h.close()
                ext_logger.removeHandler(h)


if __name__ == "__main__":
    unittest.main()
