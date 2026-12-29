# -*- coding: utf-8 -*-
"""repo_gate 隔离单元测试：在临时合成仓库上双向验证全部 6 条规则。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import repo_gate  # noqa: E402


def _make_clean_repo(base: Path, name: str, cleanup_body: str = "# shared cleanup\n") -> Path:
    repo = base / name
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "locales").mkdir(parents=True)
    (repo / ".github" / "workflows").mkdir(parents=True)

    (repo / ".gitignore").write_text(".cache/\nbuild/\n*.log\n*.ico\n", encoding="utf-8")
    (repo / "src" / "app_params.py").write_text('APP_ID = "%s"\nVERSION = "1.2.3"\n' % name, encoding="utf-8")
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.3\n\n- init\n", encoding="utf-8")
    (repo / "README.md").write_text(f"# {name} v1.2.3\n", encoding="utf-8")
    (repo / "README.zh-CN.md").write_text(f"# {name} v1.2.3\n", encoding="utf-8")
    (repo / "locales" / "zh.json").write_text(
        json.dumps({"menu_quit": "退出", "menu_ssh": "SSH 隧道"}, ensure_ascii=False), encoding="utf-8"
    )
    (repo / "locales" / "en.json").write_text(
        json.dumps({"menu_quit": "Quit", "menu_ssh": "SSH Tunnel"}, ensure_ascii=False), encoding="utf-8"
    )
    (repo / "tests" / "test_a.py").write_text("assert True\n", encoding="utf-8")
    (repo / "tests" / "test_b.py").write_text("assert True\n", encoding="utf-8")
    (repo / "tests" / "_cleanup.py").write_text(cleanup_body, encoding="utf-8")
    (repo / ".github" / "workflows" / "tests.yml").write_text(
        "name: tests\nsteps:\n  - run: Get-ChildItem tests/test_*.py\n", encoding="utf-8"
    )
    (repo / "build.bat").write_bytes(
        b"@echo off\r\n%SystemRoot%\\System32\\findstr.exe /b /c:\"VERSION\" src\\app_params.py\r\n"
    )
    return repo


class TestRepoGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="rg-ut-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean_repos_pass_all_six_checks(self):
        r1 = _make_clean_repo(self.root, "tool-one")
        r2 = _make_clean_repo(self.root, "tool-two")
        ok, lines = repo_gate.run_repo_gate([r1, r2])
        self.assertTrue(ok, "\n".join(lines))
        self.assertTrue(any("tests/_cleanup.py 2 份一致" in ln for ln in lines))

    def test_detects_all_six_violation_categories(self):
        r1 = _make_clean_repo(self.root, "bad-tool", cleanup_body="# v1\n")
        r2 = _make_clean_repo(self.root, "peer-tool", cleanup_body="# v2\n")

        # 1) CI 漏跑 test_b.py
        (r1 / ".github" / "workflows" / "tests.yml").write_text(
            "name: tests\nsteps:\n  - run: python tests/test_a.py\n", encoding="utf-8"
        )
        ok1, msg1 = repo_gate.check_ci_tests_coverage(r1)
        self.assertFalse(ok1)
        self.assertIn("test_b.py", "\n".join(msg1))

        # 2) git 追踪 .cache/build.log
        subprocess.run(["git", "-C", str(r1), "init", "-q"], check=True)
        (r1 / ".cache").mkdir()
        (r1 / ".cache" / "build.log").write_text("log", encoding="utf-8")
        subprocess.run(["git", "-C", str(r1), "add", "-f", ".cache/build.log"], check=True)
        ok2, msg2 = repo_gate.check_git_hygiene(r1)
        self.assertFalse(ok2)
        self.assertIn(".cache/build.log", "\n".join(msg2))

        # 3) CHANGELOG 与 README 标题版本滞后
        (r1 / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.1\n", encoding="utf-8")
        (r1 / "README.md").write_text("# bad-tool v1.2.1\n", encoding="utf-8")
        ok3, msg3 = repo_gate.check_version_docs_sync(r1)
        self.assertFalse(ok3)
        joined3 = "\n".join(msg3)
        self.assertIn("CHANGELOG", joined3)
        self.assertIn("README.md", joined3)

        # 4) locales 缺键 + 混排无空格
        (r1 / "locales" / "zh.json").write_text(
            json.dumps({"menu_quit": "退出", "bad_space": "启动Demo", "only_zh": "仅中"}, ensure_ascii=False),
            encoding="utf-8",
        )
        ok4, msg4 = repo_gate.check_locales_consistency(r1)
        self.assertFalse(ok4)
        joined4 = "\n".join(msg4)
        self.assertIn("only_zh", joined4)
        self.assertIn("bad_space", joined4)

        # 5) bat 非 ASCII + 硬编码盘符路径 + 裸名 powershell
        (r1 / "build.bat").write_bytes(
            "@echo off\nrem 中文注释\nset PY=D:\\Example\\Python\\python.exe\npowershell -Command echo ok\n".encode("utf-8")
        )
        ok5, msg5 = repo_gate.check_bat_hygiene_and_safety(r1)
        self.assertFalse(ok5)
        joined5 = "\n".join(msg5)
        self.assertIn("LF-only", joined5)
        self.assertIn("非 ASCII", joined5)
        self.assertIn("硬编码本机盘符绝对路径", joined5)
        self.assertIn("裸名系统命令", joined5)

        # 6) _cleanup.py 跨仓不一致
        ok6, msg6 = repo_gate.check_cleanup_wrapper_parity([r1, r2])
        self.assertFalse(ok6)
        self.assertIn("不一致", "\n".join(msg6))

    def test_workflow_cli_parity_catches_bad_flags_and_missing_lastexitcode(self):
        repo = _make_clean_repo(self.root, "wf-tool")
        rel_wf = repo / ".github" / "workflows" / "release.yml"

        # 合法多行 PowerShell 调用 + $LASTEXITCODE 守卫 -> PASS
        rel_wf.write_text(
            "name: release\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - name: Package\n"
            "        shell: pwsh\n"
            "        run: |\n"
            "          python src/template/build_release/package_release.py `\n"
            "            --tool-dir . `\n"
            "            --source-dir \"release/$pkg\" `\n"
            "            --output-zip \"release/$pkg-windows-x64.zip\" `\n"
            "            --app-id \"$appId\" `\n"
            "            --version \"${{ steps.version.outputs.version }}\" `\n"
            "            --layout nested\n"
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
            "      - name: Rehearsal\n"
            "        shell: pwsh\n"
            "        run: |\n"
            "          python src/template/ota_test/run_local_ota_rehearsal.py `\n"
            "            --tool-dir . `\n"
            "            --zip \"release/$pkg-windows-x64.zip\" `\n"
            "            --version \"$version\" `\n"
            "            --no-smoke\n"
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
            "      - name: Publish\n"
            "        shell: pwsh\n"
            "        run: |\n"
            "          gh release create $tag \"release/$pkg.zip\"\n"
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n",
            encoding="utf-8",
        )
        ok_good, msgs_good = repo_gate.check_workflow_cli_parity(repo)
        self.assertTrue(ok_good, "\n".join(msgs_good))

        # 反向 1：向模板脚本传不存在的旗标 -> 当场在本地报红
        rel_wf.write_text(
            "name: release\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - name: Rehearsal\n"
            "        shell: pwsh\n"
            "        run: |\n"
            "          python src/template/ota_test/run_local_ota_rehearsal.py `\n"
            "            --tool-dir . `\n"
            "            --zip \"release/$pkg.zip\" `\n"
            "            --totally-unknown-flag\n"
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n",
            encoding="utf-8",
        )
        ok_bad_flag, msgs_bad_flag = repo_gate.check_workflow_cli_parity(repo)
        self.assertFalse(ok_bad_flag)
        self.assertIn("--totally-unknown-flag", "\n".join(msgs_bad_flag))

        # 反向 2：漏写 $LASTEXITCODE 退出码守卫 -> 当场在本地报红
        rel_wf.write_text(
            "name: release\n"
            "jobs:\n"
            "  build:\n"
            "    steps:\n"
            "      - name: Package\n"
            "        shell: pwsh\n"
            "        run: |\n"
            "          python src/template/build_release/package_release.py --tool-dir . --layout flat\n"
            "          Get-ChildItem release | Format-Table Name, Length\n",
            encoding="utf-8",
        )
        ok_no_guard, msgs_no_guard = repo_gate.check_workflow_cli_parity(repo)
        self.assertFalse(ok_no_guard)
        self.assertIn("$LASTEXITCODE", "\n".join(msgs_no_guard))


if __name__ == "__main__":
    unittest.main()
