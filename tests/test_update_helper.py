# -*- coding: utf-8 -*-
"""update_helper 隔离单元测试：Zip Slip、快照失败拦截、防重入锁、编码、多语言与清扫。"""
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import temp_kit  # noqa: E402
from update_helper import update_helper as uh  # noqa: E402


def _make_zip_bytes(entries: dict[str, bytes], symlinks: list[str] | None = None) -> tuple[bytes, str]:
    with tempfile.TemporaryDirectory(prefix="uh-zip-") as td:
        zp = Path(td) / "pkg.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, content in entries.items():
                z.writestr(name, content)
            for link_name in symlinks or []:
                zi = zipfile.ZipInfo(link_name)
                zi.create_system = 3
                zi.external_attr = (0o120777 << 16)
                z.writestr(zi, "/etc/passwd")
        raw = zp.read_bytes()
    return raw, hashlib.sha256(raw).hexdigest()


class TestUpdateHelper(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="uh-ut-")
        self.root = Path(self._tmp.name)
        uh._PUBLISHED["ready"] = None
        uh._PUBLISHED["pending_cmd"] = None

    def tearDown(self):
        uh._PUBLISHED["ready"] = None
        uh._PUBLISHED["pending_cmd"] = None
        self._tmp.cleanup()

    def test_zip_slip_traversal_absolute_and_symlink_blocked(self):
        dest = self.root / "extract"
        dest.mkdir()
        bad_names = (
            "../escape.txt",
            "/abs/path.txt",
            "C:\\evil.txt",
            "C:rel.txt",
            "\\\\server\\share\\evil.txt",
            "a/../../escape.txt",
            "app/sub/C:/evil.txt",
            "app/file.txt:ads_stream",
        )
        for bad_name in bad_names:
            raw, _ = _make_zip_bytes({bad_name: b"bad", "ok.txt": b"good"})
            zp = self.root / "bad.zip"
            zp.write_bytes(raw)
            with self.assertRaises(RuntimeError):
                uh._safe_extract_zip(zp, dest, lang="en")
            self.assertEqual(list(dest.iterdir()), [], f"越界包不得落地任何文件: {bad_name}")

        raw_sym, _ = _make_zip_bytes({"ok.txt": b"good"}, symlinks=["app/link"])
        zp_sym = self.root / "sym.zip"
        zp_sym.write_bytes(raw_sym)
        with self.assertRaises(RuntimeError):
            uh._safe_extract_zip(zp_sym, dest, lang="zh")
        self.assertEqual(list(dest.iterdir()), [])

    def test_package_dir_cleared_before_extract_including_readonly(self):
        pkg_dir = self.root / "update" / "package"
        stale = pkg_dir / "old-folder" / "stale.exe"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")
        os.chmod(stale, stat.S_IREAD)

        uh._prepare_clean_package_dir(pkg_dir)
        self.assertTrue(pkg_dir.is_dir())
        self.assertEqual(list(pkg_dir.iterdir()), [])

    def test_apply_script_aborts_on_snapshot_failure_before_purge(self):
        script = uh.build_apply_script(
            self.root / "install",
            self.root / "stage",
            self.root / "work",
            self.root / "_backup",
            self.root / "update.log",
            exe_name="probe.exe",
        )
        self.assertIn('set "SNAP_RC=%ERRORLEVEL%"', script)
        self.assertIn("if %SNAP_RC% geq 8 goto snapshot_failed", script)
        self.assertIn(":snapshot_failed", script)
        self.assertLess(
            script.index("if %SNAP_RC% geq 8 goto snapshot_failed"),
            script.index('"%STAGE%" "%TARGET%" /e /purge'),
        )

    def test_download_creates_dir_before_marking_staging_and_reentry_lock(self):
        raw, digest = _make_zip_bytes({"my-helper/probe.exe": b"new-bin"})
        entered = threading.Event()
        release = threading.Event()

        def fake_dl(url, dest, timeout=120.0, progress=None):
            dest_p = Path(dest)
            dest_p.parent.mkdir(parents=True, exist_ok=True)
            if dest_p.name.endswith(".zip"):
                entered.set()
                release.wait(timeout=5.0)
                dest_p.write_bytes(raw)
            else:
                dest_p.write_text(f"{digest}  pkg.zip\n", encoding="utf-8")

        staging = self.root / "fresh-staging"
        tmpdir = self.root / "tmp"
        tmpdir.mkdir()
        install = self.root / "install"
        install.mkdir()

        errors = []
        result = []

        def run_first():
            try:
                res = uh.download_and_prepare(
                    "2.0.0", str(install), str(staging),
                    exe_name="probe.exe", lang="en",
                )
                result.append(res)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(uh, "_download", side_effect=fake_dl), \
             mock.patch.object(uh, "tempfile", types.SimpleNamespace(gettempdir=lambda: str(tmpdir))):
            t = threading.Thread(target=run_first)
            t.start()
            self.assertTrue(entered.wait(timeout=3.0))
            # 此时 staging 必须已存在且已写入标记文件
            self.assertTrue(temp_kit.is_managed_staging(staging))
            # 并发第二次下载必须被非阻塞锁立即拒绝
            with self.assertRaises(RuntimeError) as ctx:
                uh.download_and_prepare("2.0.0", str(install), str(staging), exe_name="probe.exe", lang="en")
            self.assertIn("already in progress", str(ctx.exception))
            release.set()
            t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(result), 1)
        self.assertTrue(Path(result[0]).is_file())

    def test_require_frozen_guard(self):
        self.assertFalse(uh.is_frozen_install())
        with self.assertRaises(RuntimeError) as ctx:
            uh.download_and_prepare("2.0.0", self.root, self.root / "u", require_frozen=True, lang="en")
        self.assertIn("frozen", str(ctx.exception).lower())

    def test_write_apply_script_strict_crlf_and_non_ansi_utf8_fallback(self):
        # 1) 纯 ASCII（mbcs 分支）：输入为 LF-only 时落盘仍须严格 CRLF
        ascii_path = self.root / "ascii.bat"
        uh._write_apply_script(ascii_path, "@echo off\nset \"TARGET=C:\\Path\\app\"\necho ok\n")
        raw_ascii = ascii_path.read_bytes()
        self.assertNotIn(b"\n", raw_ascii.replace(b"\r\n", b""))
        self.assertGreaterEqual(raw_ascii.count(b"\r\n"), 3)

        # 2) 非 ANSI Unicode（UTF-8 + chcp 65001 分支）：同样须严格 CRLF 且不丢字符
        script_path = self.root / "unicode.bat"
        text = "@echo off\nset \"TARGET=C:\\Path\\uni_更新_αβγ_🚀\\app\"\necho ok\n"
        uh._write_apply_script(script_path, text)
        raw = script_path.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        decoded = raw.decode("utf-8")
        self.assertTrue(decoded.startswith("@echo off\r\nchcp 65001 >nul\r\n"))
        self.assertIn("uni_更新_αβγ_🚀", decoded)
        self.assertNotIn("?", decoded)

    def test_real_cmd_executes_non_ansi_unicode_apply_script(self):
        if os.name != "nt":
            self.skipTest("Windows cmd.exe only")
        uni_dir = self.root / "uni_更新_αβγ_🚀"
        install = uni_dir / "install"
        work = uni_dir / "work"
        stage = work / "package"
        backup = uni_dir / "_backup"
        log_file = uni_dir / "update.log"
        marker = self.root / "restarted.txt"
        install.mkdir(parents=True)
        stage.mkdir(parents=True)

        exe_name = "probe.vbs"
        (install / exe_name).write_text("' old build\r\n", encoding="utf-8")
        (install / "old.txt").write_text("old", encoding="utf-8")
        vbs_body = (
            'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
            f'Set f = fso.CreateTextFile("{str(marker)}", True)\r\n'
            'f.WriteLine "ok"\r\n'
            'f.Close\r\n'
        )
        (stage / exe_name).write_text(vbs_body, encoding="utf-8")
        (stage / "new.txt").write_text("new", encoding="utf-8")

        script_text = uh.build_apply_script(
            install, stage, work, backup, log_file, exe_name=exe_name,
        )
        script_path = self.root / "apply_unicode.bat"
        uh._write_apply_script(script_path, script_text)

        raw = script_path.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertIn(b"chcp 65001 >nul\r\n", raw)

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [uh._cmd_exe_path(), "/c", str(script_path)],
            capture_output=True,
            creationflags=flags,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr!r} stdout={res.stdout!r}")
        self.assertTrue((install / "new.txt").is_file())
        self.assertFalse((install / "old.txt").exists())
        self.assertTrue((backup / "old.txt").is_file())
        self.assertFalse(work.exists())
        self.assertFalse(script_path.exists())
        log_text = log_file.read_text(encoding="utf-8", errors="replace")
        self.assertIn("done", log_text)
        deadline = time.time() + 10.0
        while time.time() < deadline and not marker.is_file():
            time.sleep(0.1)
        self.assertTrue(marker.is_file())

    def test_launch_pending_cmd_uses_full_system32_cmd_path(self):
        with mock.patch.object(uh.subprocess, "Popen") as mock_popen:
            ok = uh.launch_pending_cmd(str(self.root / "apply.bat"), log=lambda *a: None)
            self.assertTrue(ok)
            argv = mock_popen.call_args[0][0]
            self.assertTrue(argv[0].lower().endswith("\\system32\\cmd.exe"))
            flags = mock_popen.call_args[1]["creationflags"]
            self.assertEqual(flags, getattr(uh.subprocess, "CREATE_NO_WINDOW", 0))

    def test_bilingual_messages_and_sweep_extra_dirs(self):
        err403 = types.SimpleNamespace(code=403)
        self.assertIn("配额", uh.http_error_hint(err403, lang="zh"))
        self.assertIn("rate limit", uh.http_error_hint(err403, lang="en"))

        ok_zh, msg_zh = uh.verify_zip_sha256(self.root / "missing.zip", "", lang="zh")
        ok_en, msg_en = uh.verify_zip_sha256(self.root / "missing.zip", "", lang="en")
        self.assertFalse(ok_zh)
        self.assertFalse(ok_en)
        self.assertIn("缺少", msg_zh)
        self.assertIn("missing", msg_en.lower())

        upd = self.root / "custom_update"
        upd.mkdir()
        marker = uh.failed_marker_path(upd)
        marker.write_text("rc=16", encoding="utf-8")
        note = uh.pop_failed_update_note(upd, log=lambda *a: None, lang="en")
        self.assertIn("rolled back", note)
        self.assertIn("rc=16", note)
        self.assertFalse(marker.exists())

        # sweep_stale_update_dirs(extra_dirs=...)
        old_stage = self.root / "custom_old_stage"
        temp_kit.mark_staging(old_stage)
        ro = old_stage / "ro.bin"
        ro.write_bytes(b"123")
        os.chmod(ro, stat.S_IREAD)
        old_ts = time.time() - 7200
        os.utime(ro, (old_ts, old_ts))
        os.utime(old_stage / temp_kit.STAGING_MARKER, (old_ts, old_ts))
        os.utime(old_stage, (old_ts, old_ts))

        fresh_stage = self.root / "custom_fresh_stage"
        temp_kit.mark_staging(fresh_stage)

        empty_tmp = self.root / "empty_tmp"
        empty_tmp.mkdir()
        with mock.patch.object(uh, "tempfile", types.SimpleNamespace(gettempdir=lambda: str(empty_tmp))):
            count = uh.sweep_stale_update_dirs(max_age=3600, extra_dirs=[old_stage, fresh_stage])
        self.assertEqual(count, 1)
        self.assertFalse(old_stage.exists())
        self.assertTrue(fresh_stage.exists())

    def test_preserve_dirs_validation_and_trailing_slash_norm(self):
        # 空列表时脚本不得带 /XD（与 1.6.0 逐字节一致）
        s_empty = uh.build_apply_script(
            self.root / "install", self.root / "stage", self.root / "work",
            self.root / "_backup", self.root / "update.log",
            exe_name="probe.exe", preserve_dirs=(),
        )
        self.assertNotIn("/XD", s_empty)

        # 裸字符串必须抛 TypeError 防逐字符拆分
        with self.assertRaises(TypeError):
            uh.build_apply_script(
                self.root / "install", self.root / "stage", self.root / "work",
                self.root / "_backup", self.root / "update.log",
                preserve_dirs="asr-modules",
            )

        # 路径遍历、元字符、控制字符、尾点/空格、Windows 保留名均须 fail-closed
        for bad in ("", " ", " a", "a ", ".", "..", "../x", "a/b", "a\\b",
                    "a:b", "a*b", "a?b", "a&b", "a|b", "a%b", "a^b", "a!b",
                    "a;b", "a\nb", "a.", "CON", "nul", "COM1", "lpt9.txt"):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                uh._normalize_preserve_dirs([bad])

        # 启用 preserve_dirs 时拒绝裸盘符根目录，并剥离普通目录末尾斜杠防 \\ 失配
        with self.assertRaises(ValueError):
            uh.build_apply_script(
                "C:\\", self.root / "stage", self.root / "work",
                self.root / "_backup", self.root / "update.log",
                preserve_dirs=("asr-modules",),
            )
        s_pd = uh.build_apply_script(
            str(self.root / "install") + "\\",
            str(self.root / "stage") + "\\",
            self.root / "work",
            self.root / "_backup",
            self.root / "update.log",
            exe_name="probe.exe",
            preserve_dirs=("asr-modules", "LLM-Modules", "asr-modules"),
        )
        self.assertIn(f'set "TARGET={os.path.normpath(str(self.root / "install"))}"', s_pd)
        self.assertNotIn("\\\\asr-modules", s_pd)
        self.assertIn('/XD "%TARGET%\\asr-modules" "%TARGET%\\LLM-Modules"', s_pd)
        self.assertIn('/XD "%TARGET%\\asr-modules" "%STAGE%\\asr-modules" "%TARGET%\\LLM-Modules" "%STAGE%\\LLM-Modules"', s_pd)
        self.assertIn('/XD "%TARGET%\\asr-modules" "%SNAPSHOT%\\asr-modules" "%TARGET%\\LLM-Modules" "%SNAPSHOT%\\LLM-Modules"', s_pd)

    def test_preserve_dirs_real_cmd_upgrade_and_rollback(self):
        if os.name != "nt":
            self.skipTest("Windows cmd.exe only")
        # 1) 正常升级：安装目录有 user-models/keep.bin，新包也含同名占位目录 -> 必须完全保留原文件且不进 _backup
        install = self.root / "inst_ok"
        stage = self.root / "work_ok" / "pkg"
        work = self.root / "work_ok"
        backup = self.root / "_backup_ok"
        log_file = self.root / "update_ok.log"
        marker = self.root / "marker_ok.txt"
        (install / "user-models" / "sub").mkdir(parents=True)
        (stage / "user-models").mkdir(parents=True)
        exe_name = "probe.vbs"
        (install / exe_name).write_text("' old\r\n", encoding="utf-8")
        (install / "old.txt").write_text("old", encoding="utf-8")
        (install / "user-models" / "sub" / "model.bin").write_text("KEEP", encoding="utf-8")
        vbs_body = (
            'CreateObject("Scripting.FileSystemObject")'
            f'.CreateTextFile("{str(marker)}", True).Write "ok"\r\n'
        )
        (stage / exe_name).write_text(vbs_body, encoding="utf-8")
        (stage / "new.txt").write_text("new", encoding="utf-8")
        (stage / "user-models" / "placeholder.txt").write_text("BAD", encoding="utf-8")

        script_text = uh.build_apply_script(
            str(install) + "\\", str(stage) + "\\", work, backup, log_file,
            exe_name=exe_name, preserve_dirs=("user-models",),
        )
        sp = self.root / "apply_preserve_ok.bat"
        uh._write_apply_script(sp, script_text)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run([uh._cmd_exe_path(), "/c", str(sp)], capture_output=True, creationflags=flags, timeout=60)
        self.assertEqual(res.returncode, 0)
        self.assertTrue((install / "user-models" / "sub" / "model.bin").is_file())
        self.assertEqual((install / "user-models" / "sub" / "model.bin").read_text(encoding="utf-8"), "KEEP")
        self.assertFalse((install / "user-models" / "placeholder.txt").exists())
        self.assertFalse((install / "old.txt").exists())
        self.assertTrue((install / "new.txt").is_file())
        self.assertFalse((backup / "user-models").exists())
        self.assertTrue((backup / "old.txt").is_file())
        deadline = time.time() + 10.0
        while time.time() < deadline and not marker.is_file():
            time.sleep(0.1)
        self.assertTrue(marker.is_file())

        # 2) 失败回滚：模拟 :install_failed 从快照回铺，验证受保护目录绝不被回滚 /purge 误删
        inst2 = self.root / "inst_rb"
        snap2 = self.root / "snap_rb"
        (inst2 / "user-models").mkdir(parents=True)
        snap2.mkdir(parents=True)
        (inst2 / "user-models" / "keep.bin").write_text("SURVIVE_ROLLBACK", encoding="utf-8")
        (inst2 / "partial_new.txt").write_text("partial", encoding="utf-8")
        (snap2 / "old.txt").write_text("restored", encoding="utf-8")
        rb_cmd = [
            os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Robocopy.exe"),
            str(snap2), str(inst2), "/e", "/purge",
            "/XD", str(inst2 / "user-models"), str(snap2 / "user-models"),
            "/njh", "/njs", "/nfl", "/ndl", "/R:1", "/W:1",
        ]
        rc_rb = subprocess.run(rb_cmd, capture_output=True, creationflags=flags, timeout=30).returncode
        self.assertLess(rc_rb, 8)
        self.assertTrue((inst2 / "user-models" / "keep.bin").is_file())
        self.assertTrue((inst2 / "old.txt").is_file())
        self.assertFalse((inst2 / "partial_new.txt").exists())


if __name__ == "__main__":
    unittest.main()
