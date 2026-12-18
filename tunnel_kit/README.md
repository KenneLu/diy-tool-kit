# tunnel_kit —— SSH 反向隧道统一管理组件

## 定位

为需要维护远端 SSH 反向端口转发的桌面工具提供统一的参数构造、三层健康探测、指数退避自愈与有界停止逻辑。

## 对外接口

| 符号 | 说明 |
|---|---|
| `TunnelTarget(target, *, probe=None, spawn, matches=None, params=None, remote_bind=None, log=print)` | 单个 SSH 目标的隧道生命周期管理器；`remote_bind`（如 `"127.0.0.1"`）在启动时透传给 `build_reverse_args` |
| `build_reverse_args(target, *, alive=None, remote_bind=None)` | 构造 `-N`、保活参数、`ExitOnForwardFailure=yes`、`-p`、`-R` 与目标地址的命令行参数列表 |
| `ensure()` | 幂等维持隧道：存活复位退避与失败计数；连续 `confirm_n` 次失败后按退避窗口重连 |
| `start()` / `stop_owned_only(wait_timeout=3.0)` | 拉起隧道进程 / 仅终止本对象持有的 `OWNED` 进程（先 `terminate()` 等待超时后 `kill()` 兜底） |
| `monitor_once(on_reconnect=None)` | 供外部监控循环每拍调用，重连成功时触发 `on_reconnect` |
| `DEFAULTS` | 默认参数字典：`confirm_n=3`、`backoff_start_s=30.0`、`backoff_max_s=600.0`、`server_alive_interval=30`、`server_alive_count_max=3` |

## 三层探测与异常语义

1. 本机服务健康：交由 `service_link` 负责，服务就绪后再启动隧道；
2. 隧道进程存活：`OWNED` 态检查 `proc.poll()`；`ADOPTED` 态优先用 `psutil`、无 `psutil` 时用全路径 PowerShell CIM 查询 `Win32_Process.CommandLine` 并匹配 `matches(cmdline)`；
3. 远端转发链路：调用方注入的 `probe()` 回调；探测回调或进程命令行枚举抛异常时按 fail-open 处理（保持现有 `OWNED`/`ADOPTED` 状态不触发误重连，`NONE` 态仍返回 `False`）。

## 停止进程边界

仅允许按 `OWNED` 进程句柄执行终止；收养扫描严格匹配命令行特征（如 `-N -R <port>` 与目标地址），严禁按进程名 `ssh` 批量结束用户自有连接。
