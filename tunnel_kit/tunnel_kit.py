# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tunnel_kit | TEMPLATE-VER: 0.2.0
"""tunnel_kit｜SSH 反向隧道统一管理组件：启动、三层探测、退避自愈与有界停止。

核心机制：
  * 三层健康探测：本机服务健康（由 `service_link` 负责）→ 隧道进程存活
    （`OWNED` 查 `proc.poll()`，`ADOPTED` 扫描真实进程命令行特征）→ 远端转发链路探测；
  * 退避自愈：连续 `confirm_n` 次失败确认断开，重连间隔按指数退避（默认 30s → 600s）；
  * 进程停止边界：仅终止本对象启动的 `OWNED` 进程（`terminate()` → 等待 3 秒 → 超时 `kill()`），
    不触碰收养态或用户自有 SSH 进程。
"""
import os
import subprocess
import time

# 默认参数（消费方可在 appconfig 覆盖后传入）
DEFAULTS = {
    "confirm_n": 3,            # 连续失败确认次数
    "backoff_start_s": 30.0,   # 首次重连退避
    "backoff_max_s": 600.0,    # 退避封顶（10min）
    "server_alive_interval": 30,
    "server_alive_count_max": 3,
}

# 状态常量（与 service_link 同型语义：OWNED=自己起的；ADOPTED=收养既有进程）
STATE_NONE = "none"
STATE_OWNED = "owned"
STATE_ADOPTED = "adopted"

def build_reverse_args(target, *, alive=None, remote_bind=None):
    """构造反向隧道命令行参数段（纯函数）。

    target: {"host": "user@host", "port": 22, "remote_port": 10100,
             "local_host": "127.0.0.1", "local_port": 10100}
    alive: DEFAULTS 的子集。
    remote_bind: 远端监听绑定地址（None=远端全听；"127.0.0.1"=只在远端本机听——
                 reme 形态，更收紧）。
    返回 list[str]（不含 ssh 可执行路径——密钥/密码型的可执行与认证段由消费方拼）。
    """
    a = dict(DEFAULTS, **(alive or {}))
    fwd = f"{target['remote_port']}:{target.get('local_host', '127.0.0.1')}:{target['local_port']}"
    if remote_bind:
        fwd = f"{remote_bind}:{fwd}"
    return [
        "-N",
        "-o", f"ServerAliveInterval={a['server_alive_interval']}",
        "-o", f"ServerAliveCountMax={a['server_alive_count_max']}",
        "-o", "ExitOnForwardFailure=yes",
        "-p", str(target.get("port", 22)),
        "-R", fwd,
        target["host"],
    ]

def _signature(target):
    """目标特征串（收养扫描/判重用）：-R 端口 + host。"""
    return (str(target["remote_port"]), str(target["host"]))

def _powershell_exe_path() -> str:
    """返回系统目录全路径 powershell.exe，不依赖外部 PATH。"""
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return candidate if os.path.isfile(candidate) else "powershell.exe"


def _iter_process_cmdlines():
    """读取本机活动进程的真实命令行列表。

    优先使用 `psutil.process_iter(['cmdline'])`；未安装 `psutil` 时通过全路径
    PowerShell CIM 查询 `Win32_Process.CommandLine`。
    """
    try:
        import psutil
    except ImportError:
        psutil = None

    if psutil is not None:
        cmdlines = []
        for proc in psutil.process_iter(["cmdline"]):
            try:
                parts = proc.info.get("cmdline")
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            if not parts:
                continue
            cmdlines.append(" ".join(str(p) for p in parts))
        return cmdlines

    res = subprocess.run(
        [
            _powershell_exe_path(),
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | ForEach-Object { $_.CommandLine }",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        raise RuntimeError(f"powershell CIM query failed rc={res.returncode}")
    return [line.strip() for line in (res.stdout or "").splitlines() if line.strip()]


class TunnelTarget:
    """单个 SSH 目标的隧道生命周期管理（幂等启动、三层探测、退避自愈、有界停止）。

    回调契约（由调用方注入）：
      probe()          -> bool   远端转发链路探测（None 表示跳过）
      spawn(args)      -> Popen  拉起隧道进程（具体可执行与认证参数由调用方拼接）
      matches(cmdline) -> bool   收养态命令行特征匹配谓词
      remote_bind      -> str    可选远端监听绑定地址（如 "127.0.0.1"），透传给 `build_reverse_args`
      log(*a)          -> None   日志回调
    """

    def __init__(self, target, *, probe=None, spawn, matches=None, params=None,
                 remote_bind=None, log=print):
        self.target = dict(target)
        self.probe_cb = probe
        self.spawn = spawn
        self.matches = matches or (lambda cmdline: False)
        self.params = dict(DEFAULTS, **(params or {}))
        self.remote_bind = remote_bind
        self.log = log
        self.state = STATE_NONE
        self.proc = None            # OWNED 句柄
        self.fail_streak = 0        # 连续失败计数（确认用）
        self.backoff_s = self.params["backoff_start_s"]
        self.last_action = 0.0      # 上次 start/重连时刻（退避计算）

    # ---------- 探测 ----------

    def alive(self):
        """检查隧道进程存活与远端转发链路状态，返回 bool。"""
        if self.state == STATE_OWNED and self.proc is not None:
            if self.proc.poll() is not None:
                return False
        elif self.state == STATE_ADOPTED:
            if not self._adopted_alive():
                return False
        if self.probe_cb is not None:
            try:
                return bool(self.probe_cb())
            except Exception as exc:  # noqa: BLE001
                self.log(f"tunnel probe error (fail-open, keep {self.state}): {exc}")
                return self.state in (STATE_OWNED, STATE_ADOPTED)
        return self.state in (STATE_OWNED, STATE_ADOPTED)

    def _adopted_alive(self):
        """收养态进程存活判定：读取真实进程命令行并交由 `matches(cmdline)` 判定。"""
        try:
            cmdlines = _iter_process_cmdlines()
        except Exception as exc:  # noqa: BLE001
            self.log(f"process cmdline scan failed (fail-open, skip heal): {exc}")
            return True
        for cmdline in cmdlines:
            if cmdline and self.matches(cmdline):
                return True
        return False

    # ---------- 生命周期 ----------

    def ensure(self):
        """幂等维持隧道：存活则复位计数与退避；连续失败达阈值后按退避重连。返回 `(ok, msg)`。"""
        if self.alive():
            self.fail_streak = 0
            self.backoff_s = self.params["backoff_start_s"]
            if self.state == STATE_NONE:
                self.state = STATE_ADOPTED
                return True, "adopted"
            return True, f"alive ({self.state})"
        self.fail_streak += 1
        if self.fail_streak < self.params["confirm_n"]:
            return False, f"unconfirmed ({self.fail_streak}/{self.params['confirm_n']})"
        now = time.monotonic()
        if self.last_action > 0.0 and now - self.last_action < self.backoff_s:
            return False, f"backoff ({self.backoff_s:.0f}s since last start)"
        return self.start()

    def start(self):
        """拉起新的 `OWNED` 隧道进程，透传 `remote_bind` 与保活参数。"""
        self.stop_owned_only()
        args = build_reverse_args(self.target, alive=self.params, remote_bind=self.remote_bind)
        try:
            self.proc = self.spawn(args)
        except Exception as exc:  # noqa: BLE001
            self.state, self.proc = STATE_NONE, None
            self.last_action = time.monotonic()
            self.backoff_s = min(self.backoff_s * 2, self.params["backoff_max_s"])
            self.log(f"tunnel start failed ({self.target['host']}): {exc}")
            return False, f"start failed: {exc}"
        self.state = STATE_OWNED
        self.fail_streak = 0
        self.last_action = time.monotonic()
        self.log(f"tunnel up: {self.target['host']} -R {self.target['remote_port']}")
        return True, "started"

    def stop_owned_only(self, wait_timeout: float = 3.0):
        """只终止 `OWNED` 进程：先 `terminate()`，等待超时后 `kill()` 兜底；绝不碰收养或无关进程。"""
        proc = self.proc
        if self.state == STATE_OWNED and proc is not None:
            try:
                proc.terminate()
                wait_fn = getattr(proc, "wait", None)
                if callable(wait_fn):
                    try:
                        wait_fn(timeout=wait_timeout)
                    except subprocess.TimeoutExpired:
                        kill_fn = getattr(proc, "kill", None)
                        if callable(kill_fn):
                            kill_fn()
                            try:
                                wait_fn(timeout=wait_timeout)
                            except Exception:
                                pass
            except Exception as exc:  # noqa: BLE001
                self.log(f"tunnel terminate error (ignored): {exc}")
        self.proc = None
        if self.state != STATE_ADOPTED:
            self.state = STATE_NONE

    # ---------- 自愈监控 ----------

    def monitor_once(self, *, on_reconnect=None):
        """单轮监控（消费方的循环里调）：确认死亡后重连，成功回调。返回 (ok, msg)。"""
        ok, msg = self.ensure()
        if ok and on_reconnect is not None and "started" in msg:
            try:
                on_reconnect()
            except Exception as exc:  # noqa: BLE001
                self.log(f"on_reconnect failed: {exc}")
        return ok, msg
