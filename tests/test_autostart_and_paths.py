# -*- coding: utf-8 -*-
"""autostart 与 paths 隔离单元测试（全 mock 注册表，零真实注册表/AppData 触碰）。"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import appconfig  # noqa: E402
from autostart import autostart  # noqa: E402
from paths import paths  # noqa: E402


class _FakeRegKey:
    def __init__(self, store: dict):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    REG_SZ = 1

    def __init__(self, initial: dict | None = None):
        self.store = dict(initial or {})

    def OpenKey(self, _root, _subkey, _res=0, _access=0):
        return _FakeRegKey(self.store)

    def CreateKey(self, _root, _subkey):
        return _FakeRegKey(self.store)

    def QueryValueEx(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        return key.store[name], self.REG_SZ

    def SetValueEx(self, key, name, _res, _type, value):
        key.store[name] = value

    def DeleteValue(self, key, name):
        if name not in key.store:
            raise FileNotFoundError(name)
        del key.store[name]


class TestAutostartAndPaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ap-ut-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_autostart_target_precedence_and_passthrough(self):
        runtime_exe = self.root / "runtime" / "my-helper.exe"
        stable_exe = self.root / "stable" / "my-helper.exe"
        runtime_exe.parent.mkdir(parents=True)
        stable_exe.parent.mkdir(parents=True)
        runtime_exe.write_bytes(b"exe")
        stable_exe.write_bytes(b"exe")

        fake_reg = _FakeWinreg()
        old_default = getattr(appconfig, "AUTOSTART_TARGET", "stable")
        try:
            with mock.patch.object(autostart, "winreg", fake_reg), \
                 mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", str(runtime_exe)), \
                 mock.patch.object(autostart, "_load_install_paths", return_value=(stable_exe, lambda: False)):
                # 1) 默认 stable -> 指向存在的 INSTALL_EXE
                appconfig.AUTOSTART_TARGET = "stable"
                autostart.set_autostart(True)
                self.assertEqual(fake_reg.store[autostart.AUTOSTART_KEY], f'"{stable_exe}"')

                # 2) 显式参数 target="runtime" 优先于 appconfig.AUTOSTART_TARGET="stable"
                autostart.set_autostart(True, target="runtime")
                self.assertEqual(fake_reg.store[autostart.AUTOSTART_KEY], f'"{runtime_exe}"')

                # 3) appconfig.AUTOSTART_TARGET="runtime" 驱动 migrate_autostart
                fake_reg.store[autostart.AUTOSTART_KEY] = f'"{stable_exe}"'
                appconfig.AUTOSTART_TARGET = "runtime"
                logs = []
                autostart.migrate_autostart(log=logs.append)
                self.assertEqual(fake_reg.store[autostart.AUTOSTART_KEY], f'"{runtime_exe}"')
                self.assertTrue(any("migrated" in line for line in logs))

                # 4) 非法 target 抛出 ValueError
                with self.assertRaises(ValueError):
                    autostart.get_autostart_cmd(target="invalid")
        finally:
            appconfig.AUTOSTART_TARGET = old_default

    def test_paths_removed_deprecated_and_env_strip(self):
        self.assertFalse(hasattr(paths, "process_pending_update"))
        self.assertFalse(hasattr(paths, "UPDATE_PENDING"))

        # 在子进程验证空白环境变量被 strip 忽略、带首尾空格的合法路径被 strip 保留
        data_base = self.root / "data_base"
        cfg_file = self.root / "custom.json"
        env = dict(os.environ)
        env["MY_HELPER_DATA_DIR"] = f"  {data_base}  "
        env["MY_HELPER_CONFIG"] = "   "
        code = (
            f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
            "from paths import paths; "
            "print(paths.USER_DATA_DIR); print(paths.CONFIG_PATH)"
        )
        out = subprocess.check_output([sys.executable, "-B", "-c", code], env=env, text=True).splitlines()
        self.assertEqual(Path(out[0]), data_base / "my-helper")
        self.assertEqual(Path(out[1]), data_base / "my-helper" / "config.json")

        env["MY_HELPER_CONFIG"] = f"  {cfg_file}  "
        out2 = subprocess.check_output([sys.executable, "-B", "-c", code], env=env, text=True).splitlines()
        self.assertEqual(Path(out2[1]), cfg_file)

    def test_migrate_log_dir_auto_increments_pre_logs_suffix(self):
        user_dir = self.root / "user_data"
        old_log = user_dir / "log"
        new_logs = user_dir / "logs"
        old_log.mkdir(parents=True)
        new_logs.mkdir(parents=True)
        (new_logs / "app.log").write_text("current", encoding="utf-8")
        (new_logs / "app.pre-logs.log").write_text("first-migrated", encoding="utf-8")
        (old_log / "app.log").write_text("second-old", encoding="utf-8")

        with mock.patch.object(paths, "USER_DATA_DIR", user_dir):
            moved = paths.migrate_log_dir()
        self.assertEqual(moved, 1)
        self.assertFalse(old_log.exists(), "旧 log/ 搬空后应自动删除")
        self.assertEqual((new_logs / "app.log").read_text(encoding="utf-8"), "current")
        self.assertEqual((new_logs / "app.pre-logs.log").read_text(encoding="utf-8"), "first-migrated")
        self.assertEqual((new_logs / "app.pre-logs-2.log").read_text(encoding="utf-8"), "second-old")


if __name__ == "__main__":
    unittest.main()
