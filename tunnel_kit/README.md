# tunnel_kit —— 基于 OpenSSH 的 SSH 反向隧道统一管理组件

## 定位与技术路线

本组件是全家桶桌面工具的 SSH 反向隧道统一底座，**明确采用 Windows OpenSSH 方案**（优先调用全路径 `%SystemRoot%\System32\OpenSSH\ssh.exe` 与 `ssh-add.exe`，统一使用 OpenSSH 标准目录 `~/.ssh/` 与 `~/.ssh/config`，不依赖 PuTTY / `plink.exe`）。

正因为统一走 OpenSSH 路线，本组件在主机与密钥发现阶段可直接复用用户现成的 OpenSSH 配置：
- 读取 `~/.ssh/config`（含 `Include` 与 `Host *` 默认项）自动发现可连接主机，默认过滤常见 Git 代码托管域名；
- 扫描 `~/.ssh/` 下的 OpenSSH 私钥并查询 Windows OpenSSH Agent（`ssh-add -L`）；
- 通过 `BatchMode=yes` 执行只读免密连通性检查（远端仅运行 `true`）。

## 对外接口

| 符号 | 说明 |
|---|---|
| `TunnelTarget(target, *, probe=None, spawn, matches=None, params=None, remote_bind=None, log=print)` | 单个 SSH 目标的隧道生命周期管理器；`remote_bind`（如 `"127.0.0.1"`）在启动时透传给 `build_reverse_args` |
| `TunnelManager(...)` | 多目标统一编排器：支持 `sync_targets`、`seed_wanted`、`connect_target`、`disconnect_target`、`disconnect_targets`、`connect_all_enabled`、`disconnect_all`、`probe_and_heal_once`、`wake`、`run_monitor_loop`、`scan_keys`、`discover_hosts`、`probe_host_reachable`、`any_online`、`summary`、`on_change` 与状态边沿跳变 `on_transition` |
| `build_reverse_args(target, *, alive=None, remote_bind=None)` | 构造 `-N`、保活参数、`ExitOnForwardFailure=yes`、`-p`、`-R` 与目标地址的参数段 |
| `build_ssh_command(target, local_port, remote_command=None, ...)` | 构造全路径 OpenSSH `ssh.exe`、强制 `BatchMode=yes`、目标主机前插 `--` 防选项注入的完整命令 |
| `matches_tunnel_cmdline_args(cmdline, target, local_port, ...)` | 逐参数精确匹配目标反向隧道进程，绝不做模糊子串匹配，防止误伤同机其他隧道 |
| `stop_adopted_processes(target, local_port, ...)` | 按逐参数精确签名补停收养态进程（`terminate()` → 等待 → `kill()` 兜底） |
| `resolve_ssh_exe()` / `resolve_ssh_add_exe()` | 解析系统 OpenSSH `ssh.exe` / `ssh-add.exe` 全路径 |
| `scan_local_keys()` / `scan_ssh_agent_keys()` / `target_has_key()` | 扫描 OpenSSH 标准目录 `~/.ssh` 私钥与 OpenSSH Agent（`ssh-add -L`） |
| `scan_ssh_config_hosts(...)` / `probe_ssh_host_reachable(...)` | 解析 OpenSSH `~/.ssh/config` 发现非通配/非 Git 主机，并可选执行 `BatchMode=yes` 只读免密连通性检查 |
| `validate_target()` / `validate_targets()` | 校验主机非空、端口范围（1..65535）与重复目标检测 |
| `probe_local_http_health()` / `probe_remote_http_health()` | 绕过系统代理的本机/远端 HTTP 健康探测（支持 GET `/healthz` 与 POST `/health_check`） |
| `DEFAULTS` / `PROBE_INTERVAL_CHOICES` / `IGNORED_DISCOVERY_HOSTS` | 默认参数（`confirm_n=3`、退避 `30s -> 600s`、保活 `30s × 3`）、标准巡检档位与发现阶段默认跳过的 Git 托管域名 |

## 三层探测、即时自检与停止边界

1. **三层探测**：本机服务健康 → 隧道进程存活（`OWNED` 查 `proc.poll()`；`ADOPTED` 扫描真实进程命令行精确匹配）→ 远端转发链路探测；
2. **启动零盲区**：`TunnelManager.run_monitor_loop()` 先短等本机服务就绪，随后立即执行首轮探测/连接（已有既有隧道即秒级收养点亮角标；开启“启动时自动连接”则首轮直接拉起，免去 60 秒冷等与 `confirm_n` 延迟），运行期抖动仍受 `confirm_n=3` 防抖与 `30s -> 600s` 退避保护；
3. **停止进程边界**：`stop_owned_only()` 仅终止本对象启动的 `OWNED` 进程；主动断开时仅按 `matches_tunnel_cmdline_args()` 逐参数精确匹配补停收养态进程，绝不误伤同机其他 SSH 连接。
