# -*- coding: utf-8 -*-
"""tunnel_kit 多目标编排、tunnel_ui 组件/托盘菜单与 icons 统一隧道角标单元测试。"""
from __future__ import annotations

import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from icons import icons as icon_mod  # noqa: E402
from tunnel_kit import tunnel_kit as tk_mod  # noqa: E402
from tunnel_ui import tunnel_ui as tui_mod  # noqa: E402


class _FakeProc:
    def __init__(self, *, exit_code: int | None = None, stderr_text: str = "") -> None:
        self.returncode = exit_code
        self.terminated = False
        self.killed = False
        self.stderr = io.StringIO(stderr_text)

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class _FakePsProc:
    def __init__(self, pid: int, cmdline: list[str]) -> None:
        self.pid = pid
        self.info = {"pid": pid, "cmdline": cmdline}
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


class TestTunnelKitManagerAndUI(unittest.TestCase):
    def setUp(self) -> None:
        self.target = {
            "name": "LabVM",
            "user": "dev",
            "host": "vm.example.local",
            "port": 2222,
            "key": "",
            "remote_port": 22380,
            "enabled": True,
        }

    def test_scan_local_keys_and_validate_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kit-ssh-keys-") as td:
            ssh_dir = Path(td)
            (ssh_dir / "id_rsa").write_text("dummy", encoding="utf-8")
            (ssh_dir / "id_rsa.pub").write_text("pub", encoding="utf-8")
            (ssh_dir / "id_ed25519").write_text("dummy", encoding="utf-8")
            (ssh_dir / "id_custom_vm").write_text("dummy", encoding="utf-8")
            (ssh_dir / "known_hosts").write_text("kh", encoding="utf-8")

            keys = tk_mod.scan_local_keys(ssh_dir)
            names = [Path(p).name for p in keys]
            self.assertEqual(names, ["id_ed25519", "id_rsa", "id_custom_vm"])
            self.assertTrue(tk_mod.target_has_key({"key": ""}, local_keys=keys))
            self.assertFalse(tk_mod.target_has_key({"key": ""}, local_keys=[]))
            self.assertTrue(tk_mod.target_has_key({"key": str(ssh_dir / "id_ed25519")}, local_keys=[]))

        # 合法校验 + 重复目标拦截
        norm = tk_mod.validate_targets([self.target], default_remote_port=22380)
        self.assertEqual(norm[0]["port"], 2222)
        with self.assertRaises(ValueError):
            tk_mod.validate_targets([self.target, dict(self.target, name="Dup")], default_remote_port=22380)
        with self.assertRaises(ValueError):
            tk_mod.validate_targets([{"name": "Bad", "host": ""}], default_remote_port=22380)
        with self.assertRaises(ValueError):
            tk_mod.validate_targets([dict(self.target, port=99999)], default_remote_port=22380)

    def test_exact_cmdline_match_and_double_dash_command(self) -> None:
        cmd = tk_mod.build_ssh_command(self.target, 23380, ssh_exe="ssh.exe", default_remote_port=22380)
        dd = cmd.index("--")
        self.assertEqual(cmd[dd + 1], "dev@vm.example.local")
        self.assertIn("127.0.0.1:22380:127.0.0.1:23380", cmd)

        self.assertTrue(tk_mod.matches_tunnel_cmdline_args(cmd, self.target, 23380, default_remote_port=22380))
        sibling_cmd = [
            "ssh.exe", "-N", "-p", "2222", "-R", "127.0.0.1:22333:127.0.0.1:2333", "--", "dev@vm.example.local",
        ]
        self.assertFalse(tk_mod.matches_tunnel_cmdline_args(sibling_cmd, self.target, 23380, default_remote_port=22380))

        # 省略 -p 默认按 22 端口判定：目标为 2222 时不得误匹配省略 -p 的隧道，目标为 22 时应匹配
        no_port_cmd = [
            "ssh.exe", "-N", "-R", "127.0.0.1:22380:127.0.0.1:23380", "--", "dev@vm.example.local",
        ]
        self.assertFalse(tk_mod.matches_tunnel_cmdline_args(no_port_cmd, self.target, 23380, default_remote_port=22380))
        target_port22 = dict(self.target, port=22)
        self.assertTrue(tk_mod.matches_tunnel_cmdline_args(no_port_cmd, target_port22, 23380, default_remote_port=22380))

        # 含空格可执行路径（如 Program Files 下的 ssh.exe）经 _iter_process_cmdlines 保留引号后可精确匹配
        spaced_argv = [
            r"C:\Program Files\Git\usr\bin\ssh.exe",
            "-N",
            "-p",
            "2222",
            "-R",
            "127.0.0.1:22380:127.0.0.1:23380",
            "--",
            "dev@vm.example.local",
        ]
        fake_psutil = mock.MagicMock()
        fake_psutil.process_iter.return_value = [_FakePsProc(4321, spaced_argv)]
        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            joined_cmds = tk_mod._iter_process_cmdlines()
        self.assertEqual(len(joined_cmds), 1)
        self.assertTrue(
            tk_mod.matches_tunnel_cmdline_args(joined_cmds[0], self.target, 23380, default_remote_port=22380),
            msg=f"failed to match spaced cmdline: {joined_cmds[0]!r}",
        )

    def test_monitor_loop_probe_first_adopts_existing_and_fires_single_transition(self) -> None:
        transitions: list[tuple[str, bool]] = []
        probed = threading.Event()
        remote_up = [True]

        def _remote_probe(_t, _lp):
            probed.set()
            return remote_up[0]

        with tempfile.TemporaryDirectory(prefix="kit-tm-probe-") as td:
            sample_key = str(Path(td) / "id_ed25519")
            tm = tk_mod.TunnelManager(
                local_port_getter=lambda: 23380,
                default_remote_port=22380,
                local_health_fn=lambda _p: True,
                remote_probe_fn=_remote_probe,
                scan_keys_fn=lambda: [sample_key],
                on_transition=lambda t, conn, _d: transitions.append((t["name"], conn)),
            )
        tm.sync_targets([self.target])

        stop = threading.Event()
        loop_t = threading.Thread(
            target=tm.run_monitor_loop,
            args=(stop,),
            kwargs={"interval_getter": lambda: 300, "auto_connect_getter": lambda: False, "initial_wait_local_s": 0.5},
            daemon=True,
        )
        loop_t.start()
        try:
            # 先探后等：不需等待 300s 间隔，首轮立即自动收养既有隧道并触发一次上线边沿回调
            self.assertTrue(probed.wait(timeout=3.0))
            deadline = time.monotonic() + 2.0
            while not tm.any_online() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(tm.any_online())
            self.assertEqual(tm.summary()["items"][0]["state"], tk_mod.STATE_ADOPTED)
            self.assertEqual(transitions, [("LabVM", True)])

            # 再次 wake 稳态复探：不得重复触发 transition 刷屏
            tm.wake()
            time.sleep(0.15)
            self.assertEqual(transitions, [("LabVM", True)])
        finally:
            stop.set()
            tm.wake()
            loop_t.join(timeout=3.0)

    def test_seed_wanted_auto_connects_first_round_without_confirm_n_delay(self) -> None:
        spawned: list[_FakeProc] = []
        remote_up = [False]

        def _spawn(_cmd):
            p = _FakeProc()
            spawned.append(p)
            remote_up[0] = True
            return p

        tm = tk_mod.TunnelManager(
            local_port_getter=lambda: 23380,
            default_remote_port=22380,
            local_health_fn=lambda _p: True,
            remote_probe_fn=lambda _t, _lp: remote_up[0],
            spawn_fn=_spawn,
            scan_keys_fn=lambda: [],
        )
        tm.sync_targets([self.target])
        tm.seed_wanted(True)

        summary = tm.probe_and_heal_once()
        self.assertEqual(len(spawned), 1)
        self.assertTrue(summary["any_online"])
        self.assertEqual(summary["items"][0]["state"], tk_mod.STATE_OWNED)

        # 用户主动断开后，再巡检不擅自重连
        remote_up[0] = False
        tm.disconnect_target(self.target, stop_adopted=False)
        self.assertTrue(spawned[0].terminated)
        tm.probe_and_heal_once()
        self.assertEqual(len(spawned), 1)
        self.assertFalse(tm.any_online())

    def test_build_tunnel_menu_items_pystray_contract_and_signature(self) -> None:
        import pystray

        auto_flag = [False]
        interval_val = [60]
        opened = [0]
        with tempfile.TemporaryDirectory(prefix="kit-menu-keys-") as td:
            sample_key = str(Path(td) / "id_ed25519")
            tm = tk_mod.TunnelManager(
                local_port_getter=lambda: 23380,
                default_remote_port=22380,
                local_health_fn=lambda _p: True,
                remote_probe_fn=lambda _t, _lp: False,
                scan_keys_fn=lambda: [sample_key],
            )
        tm.sync_targets([self.target])

        sig_before = tui_mod.menu_signature_part(tm, auto_connect=auto_flag[0], probe_interval=interval_val[0])
        items = tui_mod.build_tunnel_menu_items(
            pystray_mod=pystray,
            tunnel_manager=tm,
            get_targets=lambda: [self.target],
            get_auto_connect=lambda: auto_flag[0],
            on_toggle_auto_connect=lambda v: auto_flag.__setitem__(0, v),
            get_probe_interval=lambda: interval_val[0],
            on_set_probe_interval=lambda s: interval_val.__setitem__(0, s),
            on_open_settings=lambda: opened.__setitem__(0, opened[0] + 1),
            lang="zh",
        )
        menu = pystray.Menu(*items)
        # 逐项求值 enabled / checked 确认严格满足 pystray 签名契约
        count = 0
        for mi in menu.items:
            count += 1
            _ = mi.enabled
            _ = mi.checked
            if mi.submenu is not None:
                for sub in mi.submenu.items:
                    count += 1
                    _ = sub.enabled
                    _ = sub.checked
        self.assertGreater(count, 10)

        auto_flag[0] = True
        sig_after = tui_mod.menu_signature_part(tm, auto_connect=auto_flag[0], probe_interval=interval_val[0])
        self.assertNotEqual(sig_before, sig_after)

        # 600s / 1800s 档位双语文案
        self.assertEqual(tui_mod.format_interval(600, "zh"), "10 分钟")
        self.assertEqual(tui_mod.format_interval(600, "en"), "10 min")
        self.assertEqual(tui_mod.format_interval(1800, "zh"), "30 分钟")
        self.assertEqual(tui_mod.format_interval(1800, "en"), "30 min")

        # get_probe_interval=None 隐藏巡检子菜单；stop_adopted=False 透传给 disconnect_target / disconnect_all
        tm._set_state(tm.target_key(self.target), True, tk_mod.STATE_OWNED, "")
        no_iv_items = tui_mod.build_tunnel_menu_items(
            pystray_mod=pystray,
            tunnel_manager=tm,
            get_targets=lambda: [self.target],
            get_auto_connect=lambda: False,
            on_toggle_auto_connect=lambda _v: None,
            get_probe_interval=None,
            on_set_probe_interval=None,
            stop_adopted=False,
            lang="zh",
        )
        labels = [str(mi.text) for mi in no_iv_items if getattr(mi, "text", None)]
        self.assertNotIn("巡检间隔", labels)

        disc_target_ev = threading.Event()
        disc_all_ev = threading.Event()
        disc_target_flags: list[bool] = []
        disc_all_flags: list[bool] = []

        def _rec_disc_target(_t, *, stop_adopted=True, **_kw):
            disc_target_flags.append(bool(stop_adopted))
            disc_target_ev.set()

        def _rec_disc_all(*, stop_adopted=True, **_kw):
            disc_all_flags.append(bool(stop_adopted))
            disc_all_ev.set()

        with mock.patch.object(tm, "disconnect_target", side_effect=_rec_disc_target), \
             mock.patch.object(tm, "disconnect_all", side_effect=_rec_disc_all):
            target_mi = next(mi for mi in no_iv_items if "LabVM" in str(getattr(mi, "text", "")))
            disc_all_mi = next(mi for mi in no_iv_items if str(getattr(mi, "text", "")) == "全部断开")
            target_mi(None)
            disc_all_mi(None)
            self.assertTrue(disc_target_ev.wait(timeout=3.0))
            self.assertTrue(disc_all_ev.wait(timeout=3.0))
        self.assertEqual(disc_target_flags, [False])
        self.assertEqual(disc_all_flags, [False])

    def test_tunnel_tab_frame_render_and_non_clobbering_status_refresh(self) -> None:
        import tkinter as tk

        targets_store = [dict(self.target)]
        auto_flag = [False]
        interval_val = [60]
        statuses: list[str] = []

        with tempfile.TemporaryDirectory(prefix="kit-tab-keys-") as td:
            sample_key = str(Path(td) / "id_ed25519")
            tm = tk_mod.TunnelManager(
                local_port_getter=lambda: 23380,
                default_remote_port=22380,
                local_health_fn=lambda _p: True,
                remote_probe_fn=lambda _t, _lp: False,
                scan_keys_fn=lambda: [sample_key],
            )
        tm.sync_targets(targets_store)

        root = tk.Tk()
        root.withdraw()
        try:
            dark_palette = {
                "muted": "#98a2b3",
                "ok": "#4ade80",
                "error": "#f87171",
                "warn": "#fbbf24",
                "accent": "#6cb6ff",
            }
            tab = tui_mod.TunnelTabFrame(
                root,
                tunnel_manager=tm,
                get_targets=lambda: targets_store,
                on_save_targets=lambda new_t: (targets_store.__setitem__(slice(None), new_t), tm.sync_targets(new_t)),
                default_remote_port=22380,
                get_auto_connect=lambda: auto_flag[0],
                on_set_auto_connect=lambda v: auto_flag.__setitem__(0, v),
                get_probe_interval=lambda: interval_val[0],
                on_set_probe_interval=lambda s: interval_val.__setitem__(0, s),
                on_status=lambda m: statuses.append(m),
                theme_colors=dark_palette,
                lang="zh",
            )
            tab.pack(fill="both", expand=True)
            self.assertEqual(tab.verify_widgets(), [])
            self.assertEqual(tab.name_var.get(), "LabVM")
            self.assertIn("id_ed25519", tab.keys_summary_var.get())
            self.assertEqual(str(tab.tree.tag_configure("online", "foreground")), "#4ade80")
            self.assertEqual(str(tab.tree.tag_configure("offline", "foreground")), "#98a2b3")

            tab.apply_theme_colors(None)
            self.assertEqual(str(tab.tree.tag_configure("online", "foreground")), "#15803d")

            # 模拟用户正在表单输入草稿，此时后台状态翻转为在线 -> refresh_status_only 不得覆盖表单草稿
            tab.host_var.set("draft-editing.local")
            tm._set_state(tm.target_key(self.target), True, tk_mod.STATE_ADOPTED, "")
            tab.refresh_status_only()
            self.assertEqual(tab.host_var.get(), "draft-editing.local")
            row_vals = tab.tree.item("0", "values")
            self.assertIn("在线", row_vals[0])
            self.assertIn("自动检测", tab.detail_var.get())

            # _post_ui 在未注入 on_ui_post 时不得从后台线程裸调 after_idle
            called_after = []
            with mock.patch.object(tab, "after_idle", side_effect=lambda fn: called_after.append(fn)):
                bg_done = threading.Event()

                def _bg_post() -> None:
                    tab._post_ui(lambda: None)
                    bg_done.set()

                threading.Thread(target=_bg_post, daemon=True).start()
                self.assertTrue(bg_done.wait(timeout=3.0))
            self.assertEqual(called_after, [])

            # _scan_keys 必须在后台线程异步执行，不阻塞 UI 线程并通过 on_ui_post 回传刷新
            ui_tid = threading.get_ident()
            scan_tids: list[int] = []
            posted_cbs: list[object] = []
            posted_ev = threading.Event()
            release_scan = threading.Event()

            def _slow_scan_keys() -> list[str]:
                scan_tids.append(threading.get_ident())
                release_scan.wait(timeout=3.0)
                return [sample_key]

            tab.on_ui_post = lambda cb: (posted_cbs.append(cb), posted_ev.set())
            with mock.patch.object(tm, "scan_keys", side_effect=_slow_scan_keys):
                t0 = time.monotonic()
                tab._scan_keys()
                elapsed = time.monotonic() - t0
                # 立即返回，不被慢扫描阻塞
                self.assertLess(elapsed, 0.5)
                release_scan.set()
                self.assertTrue(posted_ev.wait(timeout=3.0))
            self.assertEqual(len(scan_tids), 1)
            self.assertNotEqual(scan_tids[0], ui_tid)
            self.assertEqual(len(posted_cbs), 1)
            posted_cbs[0]()
            self.assertEqual(str(tab.btn_scan_keys.cget("state")), "normal")
            self.assertTrue(any("id_ed25519" in s for s in statuses))

            # 静态确认 tunnel_ui.py 后台线程未直接调用 self.after(
            src_txt = (ROOT / "tunnel_ui" / "tunnel_ui.py").read_text(encoding="utf-8")
            self.assertNotIn("self.after(", src_txt)
        finally:
            root.destroy()

    def test_scan_ssh_config_hosts_agent_keys_and_reachability_probe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kit-openssh-cfg-") as td:
            ssh_dir = Path(td)
            (ssh_dir / "id_ed25519").write_text("dummy", encoding="utf-8")
            custom_key = ssh_dir / "vm_custom_key"
            custom_key.write_text("dummy", encoding="utf-8")
            conf_d = ssh_dir / "conf.d"
            conf_d.mkdir()
            (conf_d / "extra.conf").write_text(
                "Host build-vm # build node\n  HostName 192.0.2.20 # RFC 5737\n  User builder\n  Port 2222 # custom ssh\n",
                encoding="utf-8",
            )
            cfg_path = ssh_dir / "config"
            cfg_path.write_text(
                "\n".join(
                    [
                        "Include conf.d/*.conf",
                        'Include "unclosed_malformed.conf',
                        "",
                        "Host *",
                        "  ServerAliveInterval 30",
                        "",
                        "Host github.com",
                        "  HostName ssh.github.com",
                        "  User git",
                        "",
                        "Host lab-ubuntu # dev box",
                        "  HostName 198.51.100.10 # doc net",
                        "  User dev # owner",
                        f'  IdentityFile "{custom_key}" # explicit key',
                        "",
                        "Host existing-vm",
                        "  HostName=198.51.100.11 # eq syntax",
                        "  User=ops",
                    ]
                ),
                encoding="utf-8",
            )

            existing = [{"name": "MyVM", "user": "ops", "host": "198.51.100.11", "port": 22, "remote_port": 22380}]
            cands = tk_mod.scan_ssh_config_hosts(
                cfg_path,
                default_remote_port=22380,
                existing_targets=existing,
            )
            names = [c["name"] for c in cands]
            # github.com 必须被默认过滤；Include 与主文件主机都应被解析，行内 # 注释不得污染字段，畸形 Include 不得崩溃
            self.assertNotIn("github.com", names)
            self.assertEqual(names, ["build-vm", "lab-ubuntu", "existing-vm"])

            by_name = {c["name"]: c for c in cands}
            self.assertEqual(by_name["build-vm"]["host"], "192.0.2.20")
            self.assertEqual(by_name["build-vm"]["port"], 2222)
            self.assertEqual(by_name["build-vm"]["remote_port"], 22380)
            self.assertTrue(by_name["build-vm"]["has_key"])
            self.assertFalse(by_name["build-vm"]["already_configured"])

            self.assertEqual(by_name["lab-ubuntu"]["host"], "198.51.100.10")
            self.assertEqual(by_name["lab-ubuntu"]["user"], "dev")
            self.assertEqual(by_name["lab-ubuntu"]["key"], str(custom_key))
            self.assertTrue(by_name["lab-ubuntu"]["has_key"])
            self.assertTrue(by_name["existing-vm"]["already_configured"])

            # merge_discovered_targets 去重合并
            merged, added = tui_mod.merge_discovered_targets(
                existing,
                [by_name["build-vm"], by_name["existing-vm"]],
                default_remote_port=22380,
            )
            self.assertEqual(len(added), 1)
            self.assertEqual(added[0]["name"], "build-vm")
            self.assertEqual(len(merged), 2)

        # scan_ssh_agent_keys 模拟 ssh-add -L
        fake_agent = mock.Mock(returncode=0, stdout="ssh-ed25519 AAAAC3Nza user@host\n")
        with mock.patch.object(tk_mod.subprocess, "run", return_value=fake_agent):
            ak = tk_mod.scan_ssh_agent_keys(ssh_add_exe="ssh-add.exe")
        self.assertEqual(ak, ["user@host"])
        self.assertTrue(tk_mod.target_has_key({"key": ""}, local_keys=[], agent_keys=ak))

        # probe_ssh_host_reachable 必须走 BatchMode=yes + -- + true
        fake_ok = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(tk_mod.subprocess, "run", return_value=fake_ok) as m_run:
            ok, msg = tk_mod.probe_ssh_host_reachable(self.target, timeout_s=3.0, ssh_exe="ssh.exe")
        self.assertTrue(ok)
        self.assertEqual(msg, "OK")
        called_cmd = m_run.call_args[0][0]
        self.assertIn("BatchMode=yes", called_cmd)
        self.assertEqual(called_cmd[-3:], ["--", "dev@vm.example.local", "true"])

        fake_fail = mock.Mock(returncode=255, stderr="Permission denied (publickey).\n")
        with mock.patch.object(tk_mod.subprocess, "run", return_value=fake_fail):
            ok2, msg2 = tk_mod.probe_ssh_host_reachable(self.target, timeout_s=3.0, ssh_exe="ssh.exe")
        self.assertFalse(ok2)
        self.assertIn("Permission denied", msg2)

    def test_icons_draw_tunnel_badge_and_size_aware_state_icons(self) -> None:
        base = Image.new("RGBA", (256, 256), (34, 197, 94, 255))
        tr, tg, tb, _ = icon_mod.TUNNEL_BADGE_FILL

        def _count_yellow(img: Image.Image) -> int:
            px = img.load()
            return sum(
                1
                for y in range(img.height)
                for x in range(img.width)
                if px[x, y][3] > 200
                and abs(px[x, y][0] - tr) <= 25
                and abs(px[x, y][1] - tg) <= 25
                and abs(px[x, y][2] - tb) <= 25
            )

        # 16px 原生绘制角标必须有足够高对比黄像素（>= 10 px，显著强于 256 缩图）
        img16 = icon_mod.draw_tunnel_badge(base.resize((16, 16), Image.LANCZOS))
        self.assertGreaterEqual(_count_yellow(img16), 10)
        # 256px 不修改原图，仅返回副本
        img256 = icon_mod.draw_tunnel_badge(base)
        self.assertEqual(_count_yellow(base), 0)
        self.assertGreater(_count_yellow(img256), 1800)

        # make_state_icons 同时兼容 1 参老绘制器（含默认绑定参数闭包）与 2 参 tunnel_badge_artist
        color_by_state = {"on": (34, 197, 94, 255), "off": (100, 116, 139, 255)}
        plain_artists = {
            st: (lambda _b, _st=st: Image.new("RGBA", (256, 256), color_by_state[_st]))
            for st in ("on", "off")
        }
        wrapped_on = icon_mod.tunnel_badge_artist(plain_artists["on"])
        with tempfile.TemporaryDirectory(prefix="kit-icons-badge-") as td, \
             mock.patch.object(icon_mod, "ICON_ASSET", None), \
             mock.patch.object(icon_mod, "ICON_DRAW", lambda s: Image.new("RGBA", (s, s), (34, 197, 94, 255))), \
             mock.patch.object(icon_mod, "ICON_STATE_ARTISTS", {"on": plain_artists["on"], "on_tunnel": wrapped_on}):
            out = icon_mod.make_state_icons(td)
            self.assertEqual(set(out.keys()), {"default", "on", "on_tunnel"})
            f16 = Path(td) / "resources" / "icons" / "on_tunnel" / "16.png"
            self.assertTrue(f16.is_file())
            with Image.open(f16) as loaded16:
                self.assertEqual(loaded16.size, (16, 16))
                self.assertGreaterEqual(_count_yellow(loaded16), 10)
                # 左上背景像素必须仍为绿底，绝不能因默认参数误传被篡改
                self.assertEqual(loaded16.getpixel((2, 2)), (34, 197, 94, 255))


if __name__ == "__main__":
    unittest.main()
