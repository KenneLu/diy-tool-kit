# -*- coding: utf-8 -*-
"""service_link 与 tunnel_kit 隔离单元测试。"""
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from service_link import service_link as sl  # noqa: E402
from tunnel_kit import tunnel_kit as tk  # noqa: E402


class _FakeProc:
    def __init__(self, *, timeout_on_wait: bool = False):
        self.terminated = False
        self.killed = False
        self.wait_calls = 0
        self._timeout_on_wait = timeout_on_wait
        self._rc = None

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True
        if not self._timeout_on_wait:
            self._rc = 0

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self._timeout_on_wait and not self.killed:
            raise subprocess.TimeoutExpired(cmd="ssh", timeout=timeout)
        self._rc = 0
        return 0

    def kill(self):
        self.killed = True
        self._rc = -9


class TestServiceLinkAndTunnelKit(unittest.TestCase):
    def test_service_link_adopted_recovers_to_none_and_debounce(self):
        healthy = {"val": True}
        link = sl.ServiceLink(
            probe=lambda: healthy["val"],
            launch=lambda: _FakeProc(),
            terminate=lambda _h: None,
            adopt_pid=lambda: 12345,
            log=lambda *a: None,
            fail_threshold=3,
        )
        state, ok = link.refresh()
        self.assertEqual(state, sl.STATE_ADOPTED)
        self.assertTrue(ok)
        self.assertEqual(link.handle, 12345)

        # 前两次失败由 fail_threshold=3 防抖保持 ADOPTED
        healthy["val"] = False
        self.assertEqual(link.refresh(), (sl.STATE_ADOPTED, True))
        self.assertEqual(link.refresh(), (sl.STATE_ADOPTED, True))
        # 第三次连续失败后退回 NONE 并释放句柄，重新允许 start()
        self.assertEqual(link.refresh(), (sl.STATE_NONE, False))
        self.assertIsNone(link.handle)
        self.assertTrue(link.can_start())

    def test_service_link_wait_ready_timeout_rolls_back_state_and_handle(self):
        link = sl.ServiceLink(
            probe=lambda: False,
            launch=lambda: _FakeProc(),
            terminate=lambda _h: None,
            log=lambda *a: None,
        )
        ok, _ = link.start()
        self.assertTrue(ok)
        self.assertEqual(link.state, sl.STATE_OWNED)
        self.assertIsNotNone(link.handle)

        ready, msg = link.wait_ready(timeout=0.05, interval=0.01)
        self.assertFalse(ready)
        self.assertIn("timeout", msg)
        self.assertEqual(link.state, sl.STATE_NONE)
        self.assertIsNone(link.handle)
        self.assertTrue(link.can_start())

    def test_service_link_thread_safety(self):
        state_flag = {"up": False}
        link = sl.ServiceLink(
            probe=lambda: state_flag["up"],
            launch=lambda: _FakeProc(),
            terminate=lambda _h: None,
            log=lambda *a: None,
        )
        errors = []

        def worker(idx: int):
            try:
                for _ in range(50):
                    if idx % 2 == 0:
                        link.refresh()
                    else:
                        link.start()
                        link.stop()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(errors, [])

    def test_service_link_start_runs_launch_outside_lock_and_handles_concurrent_stop(self):
        entered = threading.Event()
        release = threading.Event()
        terminated = []
        created_proc = _FakeProc()

        def slow_launch():
            entered.set()
            release.wait(timeout=5.0)
            return created_proc

        link = sl.ServiceLink(
            probe=lambda: False,
            launch=slow_launch,
            terminate=lambda h: terminated.append(h),
            log=lambda *a: None,
        )
        start_res = []
        t = threading.Thread(target=lambda: start_res.append(link.start()))
        t.start()
        self.assertTrue(entered.wait(timeout=3.0))

        # 慢启动期间 refresh() 不应被锁阻塞，且保持过渡态
        self.assertEqual(link.refresh(), (sl.STATE_STARTING, False))
        # 启动期间收到 stop() 应立即响应并在 launch 返回后回收句柄
        ok_stop, _ = link.stop()
        self.assertTrue(ok_stop)
        self.assertEqual(link.state, sl.STATE_NONE)

        release.set()
        t.join(timeout=5.0)
        self.assertEqual(len(start_res), 1)
        self.assertFalse(start_res[0][0])
        self.assertEqual(terminated, [created_proc])
        self.assertEqual(link.state, sl.STATE_NONE)
        self.assertIsNone(link.handle)

    def test_tunnel_adopted_alive_uses_real_cmdline_and_remote_bind_and_kill_fallback(self):
        spawned_args = []
        target_cfg = {
            "host": "alice@vm.local",
            "port": 2222,
            "remote_port": 22333,
            "local_host": "127.0.0.1",
            "local_port": 2333,
        }
        proc = _FakeProc(timeout_on_wait=True)

        def fake_spawn(args):
            spawned_args.append(list(args))
            return proc

        tt = tk.TunnelTarget(
            target_cfg,
            spawn=fake_spawn,
            matches=lambda cmd: "-R 127.0.0.1:22333:127.0.0.1:2333" in cmd and "alice@vm.local" in cmd,
            remote_bind="127.0.0.1",
            log=lambda *a: None,
        )

        # 验证收养态真实命令行匹配
        tt.state = tk.STATE_ADOPTED
        with mock.patch.object(
            tk,
            "_iter_process_cmdlines",
            return_value=["ssh.exe -N -R 127.0.0.1:22333:127.0.0.1:2333 alice@vm.local"],
        ):
            self.assertTrue(tt.alive())
        with mock.patch.object(tk, "_iter_process_cmdlines", return_value=["ssh.exe -D 1080 bob@other"]):
            self.assertFalse(tt.alive())

        # 验证 start() 透传 remote_bind
        tt.state = tk.STATE_NONE
        ok, _ = tt.start()
        self.assertTrue(ok)
        self.assertIn("127.0.0.1:22333:127.0.0.1:2333", spawned_args[-1])

        # 验证 stop_owned_only() wait 超时后触发 kill()
        tt.stop_owned_only(wait_timeout=0.01)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertGreaterEqual(proc.wait_calls, 2)
        self.assertEqual(tt.state, tk.STATE_NONE)

    def test_iter_process_cmdlines_powershell_fallback_without_psutil(self):
        fake_res = subprocess.CompletedProcess(
            args=["powershell.exe"], returncode=0,
            stdout="ssh.exe -N -R 10100:127.0.0.1:10100 user@host\n\n", stderr="",
        )
        with mock.patch.dict(sys.modules, {"psutil": None}), \
             mock.patch.object(tk.subprocess, "run", return_value=fake_res) as mock_run:
            cmds = tk._iter_process_cmdlines()
        self.assertEqual(cmds, ["ssh.exe -N -R 10100:127.0.0.1:10100 user@host"])
        self.assertTrue(mock_run.call_args[0][0][0].lower().endswith("powershell.exe"))


if __name__ == "__main__":
    unittest.main()
