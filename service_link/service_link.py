# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: service_link | TEMPLATE-VER: 0.3.0
"""service_link｜服务接入与唯一性所有权状态机。

核心原则：
  * 唯一性：仅在 `STATE_NONE` 状态允许 `start()`，探测到服务已存在即拒绝重复拉起；
  * 外部自由：外部手动启动的其他实例记为旁观者（`spectators`），不阻断也不清理；
  * 有界清理：`stop()` 仅终止本对象持有的 `OWNED` 句柄或收养的 `ADOPTED` 实例，不做全量签名击杀；
  * 线程安全：内部以 `threading.RLock` 保护状态机转换、句柄与连续失败计数；
  * 稳态防抖：支持通过 `fail_threshold` 设置连续探测失败阈值，防止偶发探测抖动导致状态闪烁。

状态迁移：
  NONE ──探测健康────▶ ADOPTED ──连续失败达阈值或 stop()──▶ NONE
  NONE ──start()────▶ STARTING ──launch 成功──▶ OWNED ──stop()/进程退出/wait_ready 超时──▶ NONE
                        └── launch 抛异常──▶ NONE（回滚）
"""
import threading
import time as _time

# 状态常量
STATE_NONE = "none"          # 未发现服务
STATE_STARTING = "starting"  # launch 已发起、就绪未确认的过渡态
STATE_ADOPTED = "adopted"    # 识别并接入外部已运行服务
STATE_OWNED = "owned"        # 由当前 helper 启动并持有句柄

class ServiceLink:
    """helper 与目标服务之间的线程安全绑定状态机。

    回调契约（由调用方注入，本模块纯标准库零外部依赖）：
      probe()        -> bool        规范端点健康探测（如 GET /health_check）
      launch()       -> handle      启动服务进程并返回句柄（如 Popen）；仅在 NONE 态调用
      terminate(h)   -> None        有界终止：OWNED 传句柄，ADOPTED 传 pid
      graceful()     -> bool|None   可选；ADOPTED 优雅关闭接口（返回 True 表示已关闭）
      adopt_pid()    -> pid|None    可选；识别应答规范端点的唯一进程 pid
      log(*a)        -> None        日志回调
      fail_threshold -> int         稳态下连续失败达到该次数才判定离线（默认 1，不防抖）
    """

    def __init__(self, *, probe, launch, terminate, graceful=None,
                 adopt_pid=None, log=print, fail_threshold: int = 1):
        self.probe = probe
        self.launch = launch
        self.terminate = terminate
        self.graceful = graceful
        self.adopt_pid = adopt_pid
        self.log = log
        self.fail_threshold = max(1, int(fail_threshold))
        self._lock = threading.RLock()
        self._fail_streak = 0
        self._launch_seq = 0
        self.state = STATE_NONE
        self.handle = None       # OWNED: 进程句柄；ADOPTED: pid
        self.spectators = []     # 存续期间发现的其他实例 pid：只登记，永不清理

    # ---------- 状态收敛 ----------

    def refresh(self):
        """每轮健康检查调用：探测并收敛状态。返回 `(state, effective_healthy)`。"""
        try:
            healthy = bool(self.probe())
        except Exception:
            healthy = False
        with self._lock:
            if healthy:
                self._fail_streak = 0
                if self.state == STATE_NONE:
                    pid = None
                    if self.adopt_pid is not None:
                        try:
                            pid = self.adopt_pid()
                        except Exception as exc:
                            self.log(f"adopt pid lookup failed: {exc}")
                    self.state, self.handle = STATE_ADOPTED, pid
                    self.log(f"service adopted (pid={pid})")
                return self.state, True

            if self.state == STATE_NONE:
                self._fail_streak = 0
                return STATE_NONE, False

            if self.state == STATE_STARTING:
                return STATE_STARTING, False

            if self.state == STATE_OWNED and self.handle is not None:
                exited = getattr(self.handle, "poll", lambda: None)() is not None
                if exited:
                    self.state, self.handle = STATE_NONE, None
                    self._fail_streak = 0
                    self.log("owned service process exited; state reset to none")
                    return STATE_NONE, False

            self._fail_streak += 1
            if self._fail_streak < self.fail_threshold:
                return self.state, True

            if self.state == STATE_ADOPTED:
                self.state, self.handle = STATE_NONE, None
                self._fail_streak = 0
                self.log("adopted service no longer healthy; state reset to none")
                return STATE_NONE, False

            return self.state, False

    # ---------- 启动（唯一性守卫） ----------

    def can_start(self) -> bool:
        with self._lock:
            return self.state == STATE_NONE

    def start(self):
        """唯一性守卫下的启动。返回 `(ok, msg)`，非 NONE 态拒绝启动。

        `launch()` 在锁外执行，避免慢启动期间阻塞并发读取或停止请求；
        通过启动世代号防竞态，若启动期间收到 `stop()` 则回收新句柄并保持 `STATE_NONE`。
        """
        with self._lock:
            if self.state != STATE_NONE:
                self.log("start refused: service already running")
                return False, "service already running"
            self.state = STATE_STARTING
            self._fail_streak = 0
            self._launch_seq += 1
            my_seq = self._launch_seq
        try:
            handle = self.launch()
        except Exception as exc:
            with self._lock:
                if self.state == STATE_STARTING and self._launch_seq == my_seq:
                    self.state, self.handle = STATE_NONE, None
                    self._fail_streak = 0
            self.log(f"launch failed, rolled back to none: {exc}")
            return False, f"launch failed: {exc}"
        with self._lock:
            stale = self.state != STATE_STARTING or self._launch_seq != my_seq
            if not stale:
                self.handle = handle
                self.state = STATE_OWNED
                self._fail_streak = 0
        if stale:
            try:
                self.terminate(handle)
            except Exception as exc:
                self.log(f"terminate stale launch handle failed: {exc}")
            return False, "start aborted by stop"
        return True, "started"

    def wait_ready(self, timeout, abort_event=None, interval=0.5):
        """轮询 `probe()` 直至健康、超时或 `abort_event` 置位。返回 `(ok, msg)`。

        - `abort_event` 置位时立即返回 `(False, "aborted")`，不修改进程与状态（由退出路径统一收尾）；
        - 超时仍未就绪时回滚状态为 `STATE_NONE` 并清空句柄，防止状态机卡死在假运行态。
        """
        deadline = _time.monotonic() + max(0.0, timeout)
        while True:
            if abort_event is not None and abort_event.is_set():
                return False, "aborted"
            try:
                if self.probe():
                    with self._lock:
                        self._fail_streak = 0
                    self._fire_on_ready()
                    return True, "ready"
            except Exception as exc:
                self.log(f"probe error during wait_ready (treated as not ready): {exc}")
            if _time.monotonic() >= deadline:
                with self._lock:
                    if self.state in (STATE_STARTING, STATE_OWNED):
                        self.state = STATE_NONE
                        self.handle = None
                        self._fail_streak = 0
                        self.log(f"wait_ready timeout after {timeout}s; rolled back state to none")
                return False, f"timeout after {timeout}s"
            _time.sleep(min(interval, max(0.0, deadline - _time.monotonic())))

    def ensure_running(self, timeout=60.0, abort_event=None, interval=0.5):
        """确保服务处于运行态：已健康则收养，否则启动并等待就绪。"""
        state, healthy = self.refresh()
        if healthy:
            self._fire_on_ready()
            return True, f"adopted (state={state})"
        ok, msg = self.start()
        if not ok:
            return False, msg
        return self.wait_ready(timeout, abort_event=abort_event, interval=interval)

    def on_ready(self, callback):
        """注册就绪回调（异常不外抛，便于衔接隧道启动等后续编排）。"""
        with self._lock:
            self._on_ready_cb = callback

    def _fire_on_ready(self):
        with self._lock:
            cb = getattr(self, "_on_ready_cb", None)
        if cb is None:
            return
        try:
            cb()
        except Exception as exc:  # noqa: BLE001 - 编排回调失败不打断就绪判定
            self.log(f"on_ready callback failed: {exc}")

    # ---------- 有界清理 ----------

    def stop(self):
        """只关闭当前接入实例。返回 `(ok, msg)`。

        ADOPTED 优先尝试 `graceful()`，失败再按 pid 调 `terminate()`；
        OWNED 按句柄终止进程树；旁观者实例永不清理。
        """
        with self._lock:
            if self.state == STATE_NONE:
                return True, "service not running"
            if self.state == STATE_STARTING:
                self._launch_seq += 1
                self.state, self.handle = STATE_NONE, None
                self._fail_streak = 0
                return True, "stop requested during startup"
            if self.state == STATE_ADOPTED and self.graceful is not None:
                try:
                    if self.graceful():
                        self.log("service stopped via graceful API")
                        self.state, self.handle = STATE_NONE, None
                        self._fail_streak = 0
                        return True, "stopped gracefully"
                except Exception as exc:
                    self.log(f"graceful shutdown failed: {exc}")
            try:
                self.terminate(self.handle)
            except Exception as exc:
                self.log(f"terminate failed: {exc}")
                return False, f"terminate failed: {exc}"
            self.state, self.handle = STATE_NONE, None
            self._fail_streak = 0
            return True, "stopped"

    def note_spectators(self, pids):
        """登记发现但未接入的其他实例（只记录，永不清理）。"""
        with self._lock:
            known = set(self.spectators) | {self.handle if isinstance(self.handle, int) else None}
            for pid in pids:
                if pid is not None and pid not in known:
                    self.spectators.append(pid)
                    known.add(pid)
                    self.log(f"spectator service instance noted (pid={pid})")
