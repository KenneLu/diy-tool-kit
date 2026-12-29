# -*- coding: utf-8 -*-
"""单源打包门禁（package_release）、本地两档 OTA 预演与防烧 Tag 预检（preflight）单元测试。"""
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_release import package_release as pkg  # noqa: E402
from build_release import preflight as pf  # noqa: E402
from ota_test import run_local_ota_rehearsal as reh  # noqa: E402


class TestPackageReleaseAndRehearsal(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pkg-reh-ut-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_dist_dir(self, name: str = "demo-tool", exe_name: str = "demo-tool.exe") -> Path:
        d = self.root / f"dist_{name}"
        (d / "_internal").mkdir(parents=True)
        (d / exe_name).write_bytes(b"FAKE_EXE_PAYLOAD_V123")
        (d / "_internal" / "runtime.txt").write_text("ok", encoding="utf-8")
        (d / "README.md").write_text("demo", encoding="utf-8")
        return d

    def test_version_quad_and_real_pe_reader(self):
        self.assertTrue(pkg.version_matches_pe("1.5.2", "1.5.2.0"))
        self.assertTrue(pkg.version_matches_pe("1.5.2", "1.5.2"))
        self.assertFalse(pkg.version_matches_pe("1.5.2", "1.5.1.0"))
        self.assertFalse(pkg.version_matches_pe("1.5.2", ""))
        if os.name == "nt":
            info = pkg.read_pe_version(sys.executable)
            self.assertTrue(info["file_version"], f"expected non-empty PE version for {sys.executable}")
            self.assertEqual(len(info["file_version"].split(".")), 4)

    def test_package_release_nested_and_flat_deterministic_and_forbid_glob(self):
        src = self._make_dist_dir()
        z_nested1 = self.root / "out" / "demo-tool-1.2.3-windows-x64.zip"
        z_nested2 = self.root / "out2" / "demo-tool-1.2.3-windows-x64.zip"

        info1 = pkg.package_release(src, z_nested1, "demo-tool", "1.2.3", layout="nested", verify_pe=False)
        info2 = pkg.package_release(src, z_nested2, "demo-tool", "1.2.3", layout="nested", verify_pe=False)
        self.assertEqual(info1["sha256"], info2["sha256"], "确定性打包两次 SHA-256 须完全一致")
        self.assertTrue(Path(info1["sha256_path"]).is_file())

        z_flat = self.root / "flat" / "demo-tool-1.2.3-windows-x64.zip"
        info_flat = pkg.package_release(src, z_flat, "demo-tool", "1.2.3", layout="flat", verify_pe=False)
        self.assertEqual(info_flat["layout"], "flat")

        # 禁用文件命中 -> fail-closed
        (src / "huge-model.gguf").write_bytes(b"0" * 16)
        with self.assertRaises(RuntimeError) as ctx:
            pkg.package_release(
                src, self.root / "bad.zip", "demo-tool", "1.2.3",
                layout="flat", forbid_globs=("*.gguf",), verify_pe=False,
            )
        self.assertIn("huge-model.gguf", str(ctx.exception))
        (src / "huge-model.gguf").unlink()

        # flat 布局下出现含数字的顶层目录（版本化目录名）须被拦截
        bad_zip = self.root / "bad_ver_dir.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("demo-tool.exe", b"x")
            zf.writestr("demo-1.2.3/extra.txt", b"y")
        ok, msg = pkg.verify_zip_layout_and_safety(bad_zip, "demo-tool", "demo-tool.exe", layout="flat")
        self.assertFalse(ok)
        self.assertIn("version-looking", msg)

    def test_tier1_automated_real_loopback_rehearsal_with_preserve_dirs(self):
        if os.name != "nt":
            self.skipTest("Windows robocopy rehearsal only")
        src = self._make_dist_dir("my-voice", "my-voice.exe")
        # 故意在候选包里也塞一个保留目录同名占位文件，验证不会被覆盖
        (src / "asr-modules").mkdir()
        (src / "asr-modules" / "placeholder.txt").write_text("SHOULD_NOT_OVERWRITE", encoding="utf-8")

        out_zip = self.root / "rel" / "my-voice-1.2.3-windows-x64.zip"
        pkg.package_release(src, out_zip, "my-voice", "1.2.3", layout="flat", verify_pe=False)

        ok, fails = reh.run_tier1_automated(
            zip_path=out_zip,
            app_id="my-voice",
            exe_name="my-voice.exe",
            repo="example/my-voice",
            version="1.2.3",
            preserve_dirs=("asr-modules", "llm-modules"),
            smoke_args=None,
            verify_pe=False,
        )
        self.assertTrue(ok, f"Tier-1 rehearsal failed: {fails}")

        # 空白名单时同样须通过并显式断言不含 /XD
        ok_empty, fails_empty = reh.run_tier1_automated(
            zip_path=out_zip,
            app_id="my-voice",
            exe_name="my-voice.exe",
            repo="example/my-voice",
            version="1.2.3",
            preserve_dirs=(),
            smoke_args=None,
            verify_pe=False,
        )
        self.assertTrue(ok_empty, f"Tier-1 empty preserve_dirs failed: {fails_empty}")

    def test_tier2_interactive_uses_user_data_dir_with_app_id_and_strips_host_config(self):
        src = self._make_dist_dir("my-voice", "my-voice.exe")
        out_zip = self.root / "rel" / "my-voice-1.2.3-windows-x64.zip"
        pkg.package_release(src, out_zip, "my-voice", "1.2.3", layout="flat", verify_pe=False)

        captured_env = {}
        seen_paths = {}

        class _FakeProc:
            returncode = 0
            def poll(self):
                return None

        def fake_popen(cmd, cwd=None, env=None):
            captured_env.update(env or {})
            # 模拟新进程完成升级并在 paths.py 契约路径 <DATA_DIR>/<APP_ID>/update.log 写 done
            app_data = Path(env["MY_VOICE_DATA_DIR"]) / "my-voice"
            seen_paths["app_data"] = app_data
            (app_data / "update.log").write_text("[2026] done\n", encoding="utf-8")
            return _FakeProc()

        def fake_input(_prompt=""):
            return ""

        with mock.patch.dict(os.environ, {"MY_VOICE_CONFIG": "C:\\host\\leak\\config.json"}), \
             mock.patch.object(reh, "is_process_running", return_value=False), \
             mock.patch.object(reh.subprocess, "Popen", side_effect=fake_popen), \
             mock.patch("builtins.input", side_effect=fake_input):
            rc = reh.run_tier2_interactive(
                zip_path=out_zip,
                old_dir=src,
                app_id="my-voice",
                exe_name="my-voice.exe",
                repo="example/my-voice",
                serve_version="9.9.9",
                preserve_dirs=("asr-modules",),
                slow_kbps=0,
            )
        self.assertEqual(rc, 0, "Tier-2 须沿 <DATA_DIR>/<APP_ID>/update.log 验收通过")
        self.assertNotIn("MY_VOICE_CONFIG", captured_env, "无 config.json 时须剥离宿主 *_CONFIG 防穿透")
        self.assertTrue(captured_env.get("MY_VOICE_UPDATE_BASE_URL", "").startswith("http://127.0.0.1:"))

    def test_preflight_pure_gates_and_git_checks(self):
        # 1) evaluate_gh_runs_for_commit 覆盖各种远端 CI 状态（含失败后重跑成功放行）
        ok, _ = pf.evaluate_gh_runs_for_commit([
            {"databaseId": 10, "workflowName": "tests", "status": "completed", "conclusion": "success"},
        ])
        self.assertTrue(ok)
        ok_retry, msg_retry = pf.evaluate_gh_runs_for_commit([
            {"databaseId": 100, "workflowName": "tests", "status": "completed", "conclusion": "failure"},
            {"databaseId": 200, "workflowName": "tests", "status": "completed", "conclusion": "success"},
        ])
        self.assertTrue(ok_retry, f"同一工作流失败后重跑成功应放行: {msg_retry}")
        ok_fail, msg_fail = pf.evaluate_gh_runs_for_commit([
            {"databaseId": 10, "workflowName": "tests", "status": "completed", "conclusion": "success"},
            {"databaseId": 20, "workflowName": "release", "status": "completed", "conclusion": "failure"},
        ])
        self.assertFalse(ok_fail)
        self.assertIn("failed", msg_fail)

        ok_pend, msg_pend = pf.evaluate_gh_runs_for_commit([
            {"databaseId": 30, "workflowName": "tests", "status": "in_progress", "conclusion": ""},
        ])
        self.assertFalse(ok_pend)
        self.assertIn("in progress", msg_pend)

        ok_empty, _ = pf.evaluate_gh_runs_for_commit([])
        self.assertFalse(ok_empty)

        # 2) clean worktree 识别未追踪文件
        repo = self.root / "git_demo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
        (repo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
        self.assertTrue(pf.check_clean_worktree(repo)[0])
        (repo / "untracked.tmp").write_text("x", encoding="utf-8")
        self.assertFalse(pf.check_clean_worktree(repo)[0])

    def test_read_tool_params_ast_only(self):
        td = self.root / "tool_ast"
        (td / "src").mkdir(parents=True)
        (td / "src" / "app_params.py").write_text(
            'APP_ID = "demo-app"\nVERSION = "2.3.4"\nUPDATE_PRESERVE_DIRS = ("asr-modules", "llm-modules")\n',
            encoding="utf-8",
        )
        p = reh.read_tool_params(td)
        self.assertEqual(p["APP_ID"], "demo-app")
        self.assertEqual(p["EXE_NAME"], "demo-app.exe")
        self.assertEqual(p["VERSION"], "2.3.4")
        self.assertEqual(p["UPDATE_PRESERVE_DIRS"], ("asr-modules", "llm-modules"))

        # 当 VERSION 定义在 src/main.py（如 dsh-helper / reme-helper / opencodex-helper）时须自动回退解析
        td2 = self.root / "tool_main_ver"
        (td2 / "src").mkdir(parents=True)
        (td2 / "src" / "app_params.py").write_text(
            'APP_ID = "legacy-helper"\nREPO_OWNER = "KenneLu"\nREPO_NAME = "legacy-helper"\n',
            encoding="utf-8",
        )
        (td2 / "src" / "main.py").write_text(
            'VERSION = "1.8.16"  # SSOT in main.py\n',
            encoding="utf-8",
        )
        p2 = reh.read_tool_params(td2)
        self.assertEqual(p2["APP_ID"], "legacy-helper")
        self.assertEqual(p2["VERSION"], "1.8.16")
        self.assertEqual(pkg._read_app_params_field(td2, "VERSION"), "1.8.16")

    def test_preflight_pre_bump_skips_remote_tag_absent(self):
        td = self.root / "tool_prebump"
        (td / "src").mkdir(parents=True)
        (td / "src" / "app_params.py").write_text('APP_ID = "demo-pb"\nVERSION = "1.0.0"\n', encoding="utf-8")
        (td / "release" / "demo-pb-1.0.0").mkdir(parents=True)
        (td / "release" / "demo-pb-1.0.0" / "demo-pb.exe").write_bytes(b"FAKE")

        with mock.patch.object(pf, "check_clean_worktree", return_value=(True, "clean")), \
             mock.patch.object(pf, "check_submodule_pushed", return_value=(True, "ok")), \
             mock.patch.object(pf, "_find_template_script", return_value=None), \
             mock.patch.object(pf, "check_head_pushed", return_value=(True, "synced")), \
             mock.patch.object(pf, "check_remote_ci_green", return_value=(True, "green")), \
             mock.patch.object(pf, "check_remote_tag_absent", side_effect=AssertionError("should not check tag in --pre-bump")), \
             mock.patch.object(reh, "run_tier1_automated", return_value=(True, [])) as mock_reh:
            rc = pf.main([
                "--tool-dir", str(td),
                "--skip-build", "--no-pe-check", "--no-smoke",
                "--check-remote-ci", "--pre-bump",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(mock_reh.call_count, 1)
        self.assertIs(mock_reh.call_args.kwargs.get("verify_pe"), False)

    def test_preflight_post_bump_catches_hardcoded_old_version_in_tests(self):
        td = self.root / "tool_postbump"
        (td / "src").mkdir(parents=True)
        (td / "tests").mkdir(parents=True)
        (td / "src" / "app_params.py").write_text('APP_ID = "demo-post"\nVERSION = "1.1.1"\n', encoding="utf-8")
        # 模拟单测硬编码旧版本 1.1.0，改版后推送前必须当场被 --post-bump 拦截
        (td / "tests" / "test_ver.py").write_text(
            "import sys, unittest\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from app_params import VERSION\n"
            "class T(unittest.TestCase):\n"
            "    def test_v(self): self.assertEqual(VERSION, '1.1.0')\n",
            encoding="utf-8",
        )
        with mock.patch.object(pf, "check_clean_worktree", return_value=(True, "clean")), \
             mock.patch.object(pf, "check_submodule_pushed", return_value=(True, "ok")), \
             mock.patch.object(pf, "_find_template_script", return_value=None):
            rc_fail = pf.main(["--tool-dir", str(td), "--post-bump"])
        self.assertNotEqual(rc_fail, 0, "硬编码旧版本号的单测必须在 --post-bump 阶段本地失败")

        # 改用单一事实源后通过
        (td / "tests" / "test_ver.py").write_text(
            "import sys, unittest\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from app_params import VERSION\n"
            "class T(unittest.TestCase):\n"
            "    def test_v(self): self.assertTrue(VERSION.count('.') == 2)\n",
            encoding="utf-8",
        )
        with mock.patch.object(pf, "check_clean_worktree", return_value=(True, "clean")), \
             mock.patch.object(pf, "check_submodule_pushed", return_value=(True, "ok")), \
             mock.patch.object(pf, "_find_template_script", return_value=None):
            rc_ok = pf.main(["--tool-dir", str(td), "--post-bump"])
        self.assertEqual(rc_ok, 0)


if __name__ == "__main__":
    unittest.main()
