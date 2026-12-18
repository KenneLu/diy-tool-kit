# service_link —— 服务唯一性、接入与有界清理

## 定位

管理桌面助手与本地托管服务之间的线程安全所有权状态机，解决三个问题：服务当前是否在线、是否允许再次启动、以及停止时应负责关闭哪一个实例。

## 状态机

```text
NONE ──探测健康────────▶ ADOPTED ──连续失败达阈值 / stop()──▶ NONE
NONE ──start()────────▶ STARTING ──launch 成功──▶ OWNED ──stop() / 进程退出 / wait_ready 超时──▶ NONE
                           └── launch 抛异常──▶ NONE（回滚）
```

- **NONE**：未发现服务，允许调用 `start()`；
- **STARTING**：`start()` 已发起但尚未完成；启动抛异常时自动回滚到 `NONE`；
- **ADOPTED**：收养启动前已在运行的外部服务，登记固定 pid；探测连续失败达到 `fail_threshold` 或调用 `stop()` 后自动回到 `NONE`，避免状态卡死；
- **OWNED**：由本助手启动并持有进程句柄；进程退出、`stop()` 或 `wait_ready()` 超时后回到 `NONE`；
- **旁观者（`spectators`）**：存续期间发现的其他服务实例只登记不清理。

## 对外接口

| 成员 | 说明 |
|---|---|
| `ServiceLink(*, probe, launch, terminate, graceful=None, adopt_pid=None, log=print, fail_threshold=1)` | 构造状态机；内部使用 `threading.RLock` 保障并发安全；`fail_threshold` 控制稳态连续失败防抖次数（默认 1） |
| `refresh()` | 执行健康探测并按防抖阈值收敛状态，返回 `(state, effective_healthy)` |
| `can_start()` / `start()` | 唯一性守卫：仅 `NONE` 状态允许启动，失败自动回滚 `NONE`，返回 `(ok, msg)` |
| `wait_ready(timeout, abort_event=None, interval=0.5)` | 轮询 `probe()` 直至健康、超时或 `abort_event` 置位；就绪时触发 `on_ready` 回调；超时回滚状态与句柄到 `NONE`；`abort_event` 置位立即返回且不动进程 |
| `ensure_running(timeout=60.0, abort_event=None, interval=0.5)` | 已健康则收养，否则启动并等待就绪 |
| `on_ready(callback)` | 注册就绪回调（异常不外抛），用于衔接隧道启动等后续编排 |
| `stop()` | 有界停止：ADOPTED 优先走 `graceful()`，失败按 pid 调 `terminate()`；OWNED 按句柄终止进程树；返回 `(ok, msg)` |
| `note_spectators(pids)` | 登记未接入的旁观者实例 pid，永不清理 |

## 边界与注意事项

- **禁止全量签名击杀**：进程扫描仅用于定位应答规范端点的唯一接入 pid，绝不按命令行批量清理其他实例；
- **退出中断约定**：持有 `STOP_EVENT` 的常驻工具调用 `wait_ready()` 或 `ensure_running()` 时应传入 `abort_event=STOP_EVENT`，确保退出时立即结束等待；
- **稳态防抖用法**：托管服务偶发健康接口超时可设置 `fail_threshold=3` 等阈值，避免单次抖动导致托盘闪烁或误判离线。
