# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tunnel_kit | TEMPLATE-VER: 0.4.0
"""tunnel_kit｜SSH 反向隧道统一管理组件：基于 OpenSSH 的单目标引擎、多目标编排与主机/密钥发现。

技术路线声明（全家桶统一约定）：
  * 本组件统一采用 **OpenSSH 方案**（优先调用系统全路径 `System32\\OpenSSH\\ssh.exe` 与
    `ssh-add.exe`，读取 OpenSSH 标准目录 `~/.ssh/` 下的私钥与 `~/.ssh/config` 主机配置），
    不依赖 PuTTY / `plink.exe`；
  * 发现阶段基于 OpenSSH 标准配置：`scan_local_keys()` 扫描 `~/.ssh` 私钥，`scan_ssh_agent_keys()`
    查询 OpenSSH Agent，`scan_ssh_config_hosts()` 解析 `~/.ssh/config` 非通配主机（自动跳过常见
    Git 托管域名），并可通过 `probe_ssh_host_reachable()` 执行只读 `BatchMode=yes` 免密连通性检查；
  * 三层健康探测：本机服务健康 → 隧道进程存活（`OWNED` 查 `proc.poll()`，`ADOPTED`
    按逐参数精确签名扫描真实进程命令行，绝不做模糊子串匹配）→ 远端转发链路探测；
  * 退避自愈与即时首轮探测：
    - `TunnelTarget` 保留 `confirm_n=3` 防抖与 `30s -> 600s` 指数退避；
    - `TunnelManager` 提供多目标托管、`seed_wanted()` 自动重连意图播种、先探后等零盲区
      `run_monitor_loop()`、`wake()` 即时重探、边沿通知 `on_transition` 与失败 `stderr` 首行采集；
  * 进程停止边界：`stop_owned_only()` 仅终止本对象启动的 `OWNED` 进程；主动断开时按逐参数精确
    签名 `matches_tunnel_cmdline_args()` 补停收养态进程，绝不误伤同机其他 SSH 隧道。
"""
from __future__ import annotations

import copy
import os
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

# 默认参数（消费方可在 appconfig / TunnelManager 覆盖后传入）
DEFAULTS = {
    "confirm_n": 3,            # 连续失败确认次数（运行中防抖）
    "backoff_start_s": 30.0,   # 首次重连退避
    "backoff_max_s": 600.0,    # 退避封顶（10min）
    "server_alive_interval": 30,
    "server_alive_count_max": 3,
}

# 巡检周期标准档位（全家桶托盘与设置页共用）
PROBE_INTERVAL_CHOICES = (20, 60, 300, 900, 3600)

# `~/.ssh` 常见默认私钥名（按优先级排布；同时支持扫描同目录下其他 `id_*` 无 `.pub` 私钥）
DEFAULT_KEY_NAMES = (
    "id_ed25519",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519_opencodex_helper",
)

# 主机发现阶段默认跳过的常见代码托管域名（避免把 Git 仓库主机误当成可建反向隧道的 VM）
IGNORED_DISCOVERY_HOSTS = (
    "github.com",
    "ssh.github.com",
    "gitlab.com",
    "gitee.com",
    "bitbucket.org",
    "codeberg.org",
    "vs-ssh.visualstudio.com",
    "ssh.dev.azure.com",
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 状态常量（与 service_link 同型语义：OWNED=自己起的；ADOPTED=收养既有进程）
STATE_NONE = "none"
STATE_OWNED = "owned"
STATE_ADOPTED = "adopted"

_VALIDATION_STRINGS = {
    "zh": {
        "host_empty": "SSH 目标的主机 / IP 不能为空",
        "port_nan": "SSH 端口和远端映射端口必须是数字",
        "port_range": "端口必须在 1 到 65535 之间",
        "duplicate": "存在重复的 SSH 目标（相同主机、SSH 端口与远端端口）：{host}:{port} -> {remote_port}",
        "local_down": "本机服务（127.0.0.1:{port}）尚未就绪",
        "connected": "隧道已连接",
        "probe_timeout": "远端健康探测超时，请检查 SSH 密钥与虚拟机状态",
        "no_enabled": "没有已启用的 SSH 隧道目标",
        "all_connected": "已连接 {count} 条隧道",
    },
    "en": {
        "host_empty": "SSH target host / IP cannot be empty",
        "port_nan": "SSH port and remote port must be integers",
        "port_range": "Port must be between 1 and 65535",
        "duplicate": "Duplicate SSH target (same host, SSH port, and remote port): {host}:{port} -> {remote_port}",
        "local_down": "Local service (127.0.0.1:{port}) is not ready",
        "connected": "Tunnel connected",
        "probe_timeout": "Remote health probe timed out; check SSH key and VM status",
        "no_enabled": "No enabled SSH tunnel targets",
        "all_connected": "Connected {count} tunnel(s)",
    },
}


def _vstr(lang: str, key: str, **kwargs: Any) -> str:
    table = _VALIDATION_STRINGS.get(lang) or _VALIDATION_STRINGS["zh"]
    text = table.get(key) or _VALIDATION_STRINGS["zh"].get(key, key)
    return text.format(**kwargs) if kwargs else text


def resolve_ssh_exe() -> str:
    """优先返回系统目录 OpenSSH 客户端全路径，找不到时回退 PATH 中的 ssh。"""
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "OpenSSH" / "ssh.exe"
    if candidate.is_file():
        return str(candidate)
    return "ssh"


def resolve_ssh_add_exe() -> str:
    """优先返回系统目录 OpenSSH Agent 工具 `ssh-add.exe` 全路径，找不到时回退 PATH。"""
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "OpenSSH" / "ssh-add.exe"
    if candidate.is_file():
        return str(candidate)
    return "ssh-add"


def scan_ssh_agent_keys(
    *,
    ssh_add_exe: str | None = None,
    timeout_s: float = 3.0,
) -> list[str]:
    """查询 OpenSSH Agent（`ssh-add -L`）中已加载的公钥条目；Agent 未启动或无密钥时静默返回空列表。"""
    exe = ssh_add_exe or resolve_ssh_add_exe()
    try:
        res = subprocess.run(
            [exe, "-L"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0:
        return []
    entries: list[str] = []
    for raw in (res.stdout or "").splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("the agent has no identities"):
            continue
        parts = line.split()
        # 优先保留末尾注释或密钥类型，便于展示且不暴露完整公钥
        if len(parts) >= 3:
            entries.append(parts[2])
        elif parts:
            entries.append(parts[0])
    return entries


def scan_local_keys(
    ssh_dir: str | Path | None = None,
    key_names: tuple[str, ...] = DEFAULT_KEY_NAMES,
) -> list[str]:
    """扫描本机 OpenSSH 标准目录 `~/.ssh` 下可用的私钥文件，按常见私钥优先级返回完整路径列表。"""
    base = Path(ssh_dir).expanduser() if ssh_dir is not None else (Path.home() / ".ssh")
    if not base.is_dir():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for name in key_names:
        cand = base / name
        if cand.is_file():
            norm = str(cand)
            key_low = norm.lower()
            if key_low not in seen:
                seen.add(key_low)
                found.append(norm)
    try:
        for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file():
                continue
            fname = entry.name
            low = fname.lower()
            if not low.startswith("id_") or low.endswith(".pub") or low.endswith(".ppk"):
                continue
            norm = str(entry)
            key_low = norm.lower()
            if key_low not in seen:
                seen.add(key_low)
                found.append(norm)
    except OSError:
        pass
    return found


def target_has_key(
    target: dict[str, Any],
    local_keys: list[str] | None = None,
    agent_keys: list[str] | None = None,
) -> bool:
    """判断单个目标是否有可用私钥（显式配置存在，或留空且 `~/.ssh` / OpenSSH Agent 存在可用密钥）。"""
    configured = str(target.get("key") or "").strip()
    if configured:
        try:
            return Path(configured).expanduser().is_file()
        except OSError:
            return False
    keys = local_keys if local_keys is not None else scan_local_keys()
    if keys:
        return True
    if agent_keys is not None:
        return bool(agent_keys)
    return False


def _is_ignored_discovery_host(value: str) -> bool:
    low = (value or "").strip().lower()
    if not low:
        return True
    for dom in IGNORED_DISCOVERY_HOSTS:
        if low == dom or low.endswith("." + dom):
            return True
    return False


def _strip_inline_ssh_comment(line: str) -> str:
    """剥离 OpenSSH config 行内未加引号的 `#` 注释，保留引号内部字符。"""
    in_quote: str | None = None
    out: list[str] = []
    for ch in line:
        if in_quote:
            if ch == in_quote:
                in_quote = None
            out.append(ch)
            continue
        if ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
            continue
        if ch == "#":
            break
        out.append(ch)
    return "".join(out).strip()


def _parse_ssh_config_line(raw_line: str) -> tuple[str, str] | None:
    """解析单行 OpenSSH config（支持空格或 `=` 分隔、忽略空行与未加引号 `#` 注释）。"""
    line = _strip_inline_ssh_comment(raw_line.strip())
    if not line:
        return None
    eq_idx = line.find("=")
    sp_idx = -1
    for idx, ch in enumerate(line):
        if ch.isspace():
            sp_idx = idx
            break
    if eq_idx > 0 and (sp_idx < 0 or eq_idx < sp_idx):
        key = line[:eq_idx].strip().lower()
        val = line[eq_idx + 1 :].strip()
    elif sp_idx > 0:
        key = line[:sp_idx].strip().lower()
        val = line[sp_idx + 1 :].strip()
    else:
        return None
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1]
    return key, val


def _collect_ssh_config_blocks(
    config_file: Path,
    *,
    ssh_dir: Path,
    visited: set[str],
    out_blocks: list[tuple[list[str], dict[str, str]]],
) -> None:
    try:
        resolved = str(config_file.resolve()).lower()
    except OSError:
        resolved = str(config_file).lower()
    if resolved in visited or not config_file.is_file():
        return
    visited.add(resolved)
    try:
        lines = config_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return

    cur_patterns: list[str] | None = None
    cur_opts: dict[str, str] = {}

    def _flush() -> None:
        nonlocal cur_patterns, cur_opts
        if cur_patterns is not None:
            out_blocks.append((cur_patterns, dict(cur_opts)))
        cur_patterns = None
        cur_opts = {}

    for raw in lines:
        parsed = _parse_ssh_config_line(raw)
        if parsed is None:
            continue
        k, v = parsed
        if k == "include":
            _flush()
            try:
                inc_patterns = shlex.split(v, posix=True)
            except ValueError:
                inc_patterns = [p.strip('"').strip("'") for p in v.split() if p.strip('"').strip("'")]
            for pat in inc_patterns:
                inc = Path(pat).expanduser()
                if not inc.is_absolute():
                    inc = ssh_dir / inc
                if any(ch in str(inc) for ch in ("*", "?", "[")):
                    parent = inc.parent
                    if parent.is_dir():
                        for matched in sorted(parent.glob(inc.name)):
                            _collect_ssh_config_blocks(matched, ssh_dir=ssh_dir, visited=visited, out_blocks=out_blocks)
                else:
                    _collect_ssh_config_blocks(inc, ssh_dir=ssh_dir, visited=visited, out_blocks=out_blocks)
            continue
        if k == "host":
            _flush()
            try:
                cur_patterns = shlex.split(v, posix=True)
            except ValueError:
                cur_patterns = v.split()
            cur_opts = {}
            continue
        if k == "match":
            _flush()
            continue
        if cur_patterns is not None and k not in cur_opts:
            # OpenSSH 遵循“首个生效（first match wins）”原则
            cur_opts[k] = v
    _flush()


def scan_ssh_config_hosts(
    config_path: str | Path | None = None,
    *,
    default_remote_port: int = 22333,
    include_git_hosts: bool = False,
    existing_targets: list[dict[str, Any]] | None = None,
    local_keys: list[str] | None = None,
    agent_keys: list[str] | None = None,
) -> list[dict[str, Any]]:
    """基于 OpenSSH 配置（`~/.ssh/config`，含 `Include`）发现可连接的 SSH 主机候选列表。

    规则：
      * 跳过通配段（含 `*`、`?` 或 `!` 前缀），但继承 `Host *` 段中声明的默认 `User`/`Port`/`IdentityFile`；
      * 默认过滤常见 Git 代码托管域名（`github.com`、`gitlab.com`、`gitee.com` 等），避免误导入；
      * 对照 `existing_targets` 标记 `already_configured`，防止重复导入。
    """
    cfg_file = Path(config_path).expanduser() if config_path is not None else (Path.home() / ".ssh" / "config")
    ssh_dir = cfg_file.parent
    blocks: list[tuple[list[str], dict[str, str]]] = []
    _collect_ssh_config_blocks(cfg_file, ssh_dir=ssh_dir, visited=set(), out_blocks=blocks)
    if not blocks:
        return []

    # 收集 Host * 公共默认项（遵循首见优先）
    wildcard_defaults: dict[str, str] = {}
    for patterns, opts in blocks:
        if any(p == "*" for p in patterns):
            for k, v in opts.items():
                wildcard_defaults.setdefault(k, v)

    # 已有目标集合（用于 already_configured 标记）
    existing_identities: set[tuple[str, int]] = set()
    existing_names: set[str] = set()
    for et in (existing_targets or []):
        eh = str(et.get("host") or "").strip().lower()
        ep = int(et.get("port", 22) or 22)
        en = str(et.get("name") or "").strip().lower()
        if eh:
            existing_identities.add((eh, ep))
        if en:
            existing_names.add(en)

    resolved_local_keys = local_keys if local_keys is not None else scan_local_keys(ssh_dir)
    candidates: list[dict[str, Any]] = []
    seen_aliases: set[str] = set()
    seen_endpoints: set[tuple[str, int, str]] = set()

    for patterns, opts in blocks:
        for alias in patterns:
            if not alias or alias.startswith("!") or any(ch in alias for ch in ("*", "?")):
                continue
            alias_low = alias.lower()
            if alias_low in seen_aliases:
                continue
            seen_aliases.add(alias_low)

            merged = dict(wildcard_defaults)
            merged.update(opts)
            hostname = (merged.get("hostname") or alias).strip()
            user = (merged.get("user") or "").strip()
            try:
                port = int((merged.get("port") or "22").strip())
                if not 1 <= port <= 65535:
                    port = 22
            except ValueError:
                port = 22

            if not include_git_hosts and (_is_ignored_discovery_host(alias) or _is_ignored_discovery_host(hostname)):
                continue

            raw_key = (merged.get("identityfile") or "").strip()
            key_path = ""
            if raw_key:
                try:
                    expanded = Path(raw_key).expanduser()
                    key_path = str(expanded)
                except OSError:
                    key_path = raw_key

            ep_key = (hostname.lower(), port, user.lower())
            if ep_key in seen_endpoints:
                continue
            seen_endpoints.add(ep_key)

            cand: dict[str, Any] = {
                "name": alias,
                "alias": alias,
                "user": user,
                "host": hostname,
                "port": port,
                "remote_port": int(default_remote_port),
                "key": key_path,
                "enabled": True,
                "source": "openssh_config",
            }
            cand["has_key"] = target_has_key(cand, local_keys=resolved_local_keys, agent_keys=agent_keys)
            cand["already_configured"] = (
                (hostname.lower(), port) in existing_identities
                or (alias_low, port) in existing_identities
            )
            candidates.append(cand)
    return candidates


def probe_ssh_host_reachable(
    target: dict[str, Any],
    *,
    timeout_s: float = 4.0,
    ssh_exe: str | None = None,
    lang: str = "zh",
) -> tuple[bool, str]:
    """用 OpenSSH `BatchMode=yes` 对候选主机执行只读免密连通性检查（远端仅运行 `true`）。"""
    host = str(target.get("host") or "").strip()
    if not host:
        return False, _vstr(lang, "host_empty")
    exe = ssh_exe or resolve_ssh_exe()
    connect_timeout = max(2, min(10, int(round(timeout_s))))
    cmd = [
        exe,
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={connect_timeout}",
        "-o", "StrictHostKeyChecking=accept-new",
    ]
    key = str(target.get("key") or "").strip()
    if key:
        cmd += ["-i", str(Path(key).expanduser())]
    ssh_port = int(target.get("port", 22) or 22)
    cmd += ["-p", str(ssh_port), "--", target_connection(target), "true"]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=float(timeout_s) + 2.0,
        )
    except subprocess.TimeoutExpired:
        return False, "连接超时" if lang == "zh" else "Connection timed out"
    except OSError as exc:
        return False, str(exc)[:180]
    if res.returncode == 0:
        return True, "OK"
    first_err = ""
    for line in (res.stderr or "").splitlines():
        cleaned = line.strip()
        if cleaned:
            first_err = cleaned[:180]
            break
    return False, first_err or f"ssh exit {res.returncode}"


def target_key(target: dict[str, Any], *, default_remote_port: int = 22333) -> str:
    """目标唯一业务键：`user@host:ssh_port:remote_port`。"""
    user = str(target.get("user") or "").strip()
    host = str(target.get("host") or "").strip()
    port = int(target.get("port", 22) or 22)
    remote_port = int(target.get("remote_port", default_remote_port) or default_remote_port)
    return f"{user}@{host}:{port}:{remote_port}"


def target_connection(target: dict[str, Any]) -> str:
    """目标 SSH 连接地址：`user@host`（无用户名时为 `host`）。"""
    user = str(target.get("user") or "").strip()
    host = str(target.get("host") or "").strip()
    return f"{user}@{host}" if user else host


def validate_target(
    target: dict[str, Any],
    *,
    default_remote_port: int = 22333,
    lang: str = "zh",
) -> dict[str, Any]:
    """校验并规范化单个 SSH 目标配置，失败抛出带明确提示的 `ValueError`。"""
    host = str(target.get("host") or "").strip()
    if not host:
        raise ValueError(_vstr(lang, "host_empty"))
    out = copy.deepcopy(target)
    out["host"] = host
    out["user"] = str(target.get("user") or "").strip()
    out["name"] = str(target.get("name") or "").strip() or host
    out["key"] = str(target.get("key") or "").strip()
    out["enabled"] = bool(target.get("enabled", True))
    for field, default_val in (("port", 22), ("remote_port", int(default_remote_port))):
        raw = target.get(field, default_val)
        if raw is None or str(raw).strip() == "":
            val = default_val
        else:
            try:
                val = int(str(raw).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError(_vstr(lang, "port_nan")) from exc
        if not 1 <= val <= 65535:
            raise ValueError(_vstr(lang, "port_range"))
        out[field] = val
    return out


def validate_targets(
    targets: list[dict[str, Any]],
    *,
    default_remote_port: int = 22333,
    lang: str = "zh",
) -> list[dict[str, Any]]:
    """校验整张目标列表（字段合法性 + 防重复目标），返回规范化副本列表。"""
    seen: set[tuple[str, int, int]] = set()
    normalized: list[dict[str, Any]] = []
    for raw in targets:
        item = validate_target(raw, default_remote_port=default_remote_port, lang=lang)
        identity = (item["host"].lower(), int(item["port"]), int(item["remote_port"]))
        if identity in seen:
            raise ValueError(
                _vstr(
                    lang,
                    "duplicate",
                    host=item["host"],
                    port=item["port"],
                    remote_port=item["remote_port"],
                )
            )
        seen.add(identity)
        normalized.append(item)
    return normalized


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


def build_ssh_command(
    target: dict[str, Any],
    local_port: int,
    remote_command: str | None = None,
    *,
    ssh_exe: str | None = None,
    default_remote_port: int = 22333,
    remote_bind: str | None = "127.0.0.1",
    alive: dict[str, Any] | None = None,
) -> list[str]:
    """构造安全完整的 SSH 命令行（全路径 ssh、BatchMode、目标主机前插 `--` 防选项注入）。"""
    exe = ssh_exe or resolve_ssh_exe()
    cmd = [
        exe,
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
    ]
    key = str(target.get("key") or "").strip()
    if key:
        cmd += ["-i", str(Path(key).expanduser())]

    conn = target_connection(target)
    ssh_port = int(target.get("port", 22) or 22)
    if remote_command is None:
        reverse_args = build_reverse_args(
            {
                "host": conn,
                "port": ssh_port,
                "remote_port": int(target.get("remote_port", default_remote_port) or default_remote_port),
                "local_host": "127.0.0.1",
                "local_port": int(local_port),
            },
            alive=alive,
            remote_bind=remote_bind,
        )
        # 在目标主机前插入 "--" 阻断以 "-" 开头的主机名参数注入
        cmd += [*reverse_args[:-1], "--", reverse_args[-1]]
    else:
        cmd += ["-p", str(ssh_port), "--", conn, remote_command]
    return cmd


def _split_cmdline(cmdline: list[str] | tuple[str, ...] | str) -> list[str]:
    if isinstance(cmdline, (list, tuple)):
        return [str(part) for part in cmdline if part is not None]
    text = str(cmdline or "").strip()
    if not text:
        return []
    try:
        return shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()


def _unquote_token(tok: str) -> str:
    s = str(tok)
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def matches_tunnel_cmdline_args(
    cmdline: list[str] | tuple[str, ...] | str,
    target: dict[str, Any],
    local_port: int,
    *,
    default_remote_port: int = 22333,
    remote_bind: str | None = "127.0.0.1",
) -> bool:
    """逐参数精确匹配目标反向隧道进程，绝不做模糊子串匹配，防止误伤同机其他 SSH 隧道。"""
    args = [_unquote_token(a) for a in _split_cmdline(cmdline)]
    if not args:
        return False
    exe_name = Path(args[0]).name.lower()
    if not exe_name.startswith("ssh"):
        return False

    remote_port = int(target.get("remote_port", default_remote_port) or default_remote_port)
    fwd_core = f"{remote_port}:127.0.0.1:{int(local_port)}"
    expected_fwd = f"{remote_bind}:{fwd_core}" if remote_bind else fwd_core
    expected_conn = target_connection(target)
    expected_port = str(int(target.get("port", 22) or 22))
    if not expected_conn:
        return False

    has_exact_fwd = False
    has_exact_conn = False
    seen_port: str | None = None

    i = 1
    while i < len(args):
        tok = args[i]
        if tok == "-R" and i + 1 < len(args):
            if args[i + 1] == expected_fwd:
                has_exact_fwd = True
            i += 2
            continue
        if tok.startswith("-R") and _unquote_token(tok[2:]) == expected_fwd:
            has_exact_fwd = True
            i += 1
            continue
        if tok == "-p" and i + 1 < len(args):
            seen_port = args[i + 1]
            i += 2
            continue
        if tok.startswith("-p") and len(tok) > 2:
            seen_port = _unquote_token(tok[2:])
            i += 1
            continue
        if tok == expected_conn:
            has_exact_conn = True
        i += 1

    if not (has_exact_fwd and has_exact_conn):
        return False
    if (seen_port or "22") != expected_port:
        return False
    return True


def probe_local_http_health(
    local_port: int,
    *,
    health_path: str = "/healthz",
    expected_substring: str = '"ok":true',
    method: str = "GET",
    body: bytes | str | None = None,
    timeout_s: float = 2.0,
) -> bool:
    """绕过系统代理探测本机 HTTP 健康接口（支持 GET `/healthz` 与 POST `/health_check`）。"""
    path = health_path if health_path.startswith("/") else f"/{health_path}"
    url = f"http://127.0.0.1:{int(local_port)}{path}"
    data = None
    headers: dict[str, str] = {}
    if body is not None:
        data = body.encode("utf-8") if isinstance(body, str) else bytes(body)
        headers["Content-Type"] = "application/json"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return False
            if not expected_substring:
                return True
            text = resp.read().decode("utf-8", errors="replace").replace(" ", "").lower()
            return expected_substring.replace(" ", "").lower() in text
    except (OSError, urllib.error.URLError, ValueError):
        return False


def probe_remote_http_health(
    target: dict[str, Any],
    local_port: int,
    *,
    health_path: str = "/healthz",
    expected_substring: str = '"ok":true',
    method: str = "GET",
    body: str | None = None,
    default_remote_port: int = 22333,
    ssh_exe: str | None = None,
    timeout_s: float = 12.0,
) -> bool:
    """经 SSH 在远端用 curl 探测反向映射端口是否真实连通回本机服务。"""
    remote_port = int(target.get("remote_port", default_remote_port) or default_remote_port)
    path = health_path if health_path.startswith("/") else f"/{health_path}"
    if method.upper() == "POST":
        payload = body if body is not None else "{}"
        safe_payload = payload.replace("'", "'\\''")
        remote_cmd = (
            f"curl -sf --max-time 5 -H 'Content-Type: application/json' "
            f"-d '{safe_payload}' http://127.0.0.1:{remote_port}{path}"
        )
    else:
        remote_cmd = f"curl -sf --max-time 5 http://127.0.0.1:{remote_port}{path}"
    try:
        res = subprocess.run(
            build_ssh_command(
                target,
                local_port,
                remote_cmd,
                ssh_exe=ssh_exe,
                default_remote_port=default_remote_port,
            ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout_s,
        )
        if res.returncode != 0:
            return False
        if not expected_substring:
            return True
        return expected_substring.replace(" ", "").lower() in (res.stdout or "").replace(" ", "").lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


def _drain_first_stderr_line(stream: Any, box: dict[str, str]) -> None:
    """后台排空 SSH stderr，仅缓存首条非空错误行，避免管道缓冲区阻塞常驻隧道。"""
    if stream is None:
        return
    try:
        for line in stream:
            cleaned = (line or "").strip()
            if cleaned and not box.get("first_line"):
                box["first_line"] = cleaned[:240]
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def stop_adopted_processes(
    target: dict[str, Any],
    local_port: int,
    *,
    default_remote_port: int = 22333,
    remote_bind: str | None = "127.0.0.1",
    process_iter_fn: Callable[[], list[Any]] | None = None,
    log: Callable[..., None] = lambda *a: None,
) -> int:
    """按逐参数精确签名补停收养态隧道进程，返回停止个数。"""
    stopped = 0
    if process_iter_fn is not None:
        procs = process_iter_fn()
    else:
        try:
            import psutil

            procs = list(psutil.process_iter(["pid", "cmdline"]))
        except Exception:
            return 0

    for proc in procs:
        try:
            info = getattr(proc, "info", None) or {}
            cmdline = info.get("cmdline")
            if not cmdline:
                continue
            if not matches_tunnel_cmdline_args(
                cmdline,
                target,
                local_port,
                default_remote_port=default_remote_port,
                remote_bind=remote_bind,
            ):
                continue
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            stopped += 1
        except Exception as exc:
            log("adopted tunnel terminate skipped:", exc)
    return stopped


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
            str_parts = [str(p) for p in parts]
            if os.name == "nt":
                cmdlines.append(subprocess.list2cmdline(str_parts))
            else:
                cmdlines.append(shlex.join(str_parts))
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
        creationflags=CREATE_NO_WINDOW,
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


class TunnelManager:
    """多目标 SSH 反向隧道统一编排器（全家桶共用）。

    设计要点：
      1. 底座安全：所有目标均通过 `TunnelTarget` + `build_ssh_command` + `matches_tunnel_cmdline_args`
         托管，支持三层探活、退避自愈、失败 `stderr` 首行捕获与跨端口精确停止；
      2. 自动检测体验：`seed_wanted()` 播种期望在线意图，`run_monitor_loop()` 先立即探测再等待
         （启动零 60s 盲区；已存在既有隧道自动收养并点亮状态，勾选自动连接时首轮直接拉起），
         随时可调用 `wake()` 立即唤醒下一轮探测；
      3. 状态边沿通知：`on_transition(target, connected, detail)` 仅在 `connected` 真实翻转时触发，
         绝不因稳态巡检刷屏气泡。
    """

    def __init__(
        self,
        *,
        local_port_getter: Callable[[], int],
        default_local_port: int = 23380,
        default_remote_port: int = 22380,
        health_path: str = "/healthz",
        health_expected: str = '"ok":true',
        health_method: str = "GET",
        health_body: str | None = None,
        remote_bind: str | None = "127.0.0.1",
        local_health_fn: Callable[[int], bool] | None = None,
        remote_probe_fn: Callable[[dict[str, Any], int], bool] | None = None,
        spawn_fn: Callable[[list[str]], Any] | None = None,
        process_iter_fn: Callable[[], list[Any]] | None = None,
        scan_keys_fn: Callable[[], list[str]] | None = None,
        scan_agent_keys_fn: Callable[[], list[str]] | None = None,
        discover_hosts_fn: Callable[..., list[dict[str, Any]]] | None = None,
        probe_host_fn: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        on_transition: Callable[[dict[str, Any], bool, str], None] | None = None,
        params: dict[str, Any] | None = None,
        lang: str = "zh",
        log: Callable[..., None] = lambda *a: None,
    ) -> None:
        self._local_port_getter = local_port_getter
        self.default_local_port = int(default_local_port)
        self.default_remote_port = int(default_remote_port)
        self.health_path = health_path
        self.health_expected = health_expected
        self.health_method = health_method
        self.health_body = health_body
        self.remote_bind = remote_bind
        self._params = dict(DEFAULTS, **(params or {}))
        self._lang = lang

        self._local_health_fn = local_health_fn or (
            lambda lp: probe_local_http_health(
                lp,
                health_path=self.health_path,
                expected_substring=self.health_expected,
                method=self.health_method,
                body=self.health_body,
            )
        )
        self._remote_probe_fn = remote_probe_fn or (
            lambda t, lp: probe_remote_http_health(
                t,
                lp,
                health_path=self.health_path,
                expected_substring=self.health_expected,
                method=self.health_method,
                body=self.health_body,
                default_remote_port=self.default_remote_port,
            )
        )
        self._spawn_fn = spawn_fn
        self._process_iter_fn = process_iter_fn
        self._scan_keys_fn = scan_keys_fn or scan_local_keys
        self._scan_agent_keys_fn = scan_agent_keys_fn or scan_ssh_agent_keys
        self._discover_hosts_fn = discover_hosts_fn
        self._probe_host_fn = probe_host_fn
        self._on_change = on_change
        self._on_transition = on_transition
        self._log = log

        self._lock = threading.RLock()
        self._wake_event = threading.Event()
        self._targets: list[dict[str, Any]] = []
        self._runners: dict[str, TunnelTarget] = {}
        self._states: dict[str, dict[str, Any]] = {}
        self._wanted: dict[str, bool] = {}
        self._stderr_boxes: dict[str, dict[str, str]] = {}
        self._local_keys: list[str] = self._safe_scan_keys()
        self._agent_keys: list[str] = []

    def set_language(self, lang: str) -> None:
        self._lang = lang if lang in _VALIDATION_STRINGS else "zh"

    def _safe_scan_keys(self) -> list[str]:
        try:
            return list(self._scan_keys_fn() or [])
        except Exception as exc:  # noqa: BLE001
            self._log("scan_local_keys failed:", exc)
            return []

    def _safe_scan_agent_keys(self) -> list[str]:
        try:
            return list(self._scan_agent_keys_fn() or [])
        except Exception as exc:  # noqa: BLE001
            self._log("scan_ssh_agent_keys failed:", exc)
            return []

    def scan_keys(self) -> list[str]:
        """重新扫描 OpenSSH 标准目录 `~/.ssh` 私钥及 OpenSSH Agent，刷新摘要缓存并返回私钥路径列表。"""
        keys = self._safe_scan_keys()
        agent = self._safe_scan_agent_keys()
        with self._lock:
            self._local_keys = list(keys)
            self._agent_keys = list(agent)
        self._emit_change()
        return keys

    def discover_hosts(self, *, include_git_hosts: bool = False) -> list[dict[str, Any]]:
        """解析 OpenSSH `~/.ssh/config` 返回候选主机列表（自动标注已存在项与密钥状态）。"""
        with self._lock:
            existing = copy.deepcopy(self._targets)
            local_keys = list(self._local_keys)
            agent_keys = list(self._agent_keys)
        if self._discover_hosts_fn is not None:
            return list(
                self._discover_hosts_fn(
                    default_remote_port=self.default_remote_port,
                    include_git_hosts=include_git_hosts,
                    existing_targets=existing,
                    local_keys=local_keys,
                    agent_keys=agent_keys,
                )
            )
        return scan_ssh_config_hosts(
            default_remote_port=self.default_remote_port,
            include_git_hosts=include_git_hosts,
            existing_targets=existing,
            local_keys=local_keys,
            agent_keys=agent_keys,
        )

    def probe_host_reachable(self, target: dict[str, Any], *, timeout_s: float = 4.0) -> tuple[bool, str]:
        """对单个候选主机执行 OpenSSH `BatchMode=yes` 免密连通性检查。"""
        if self._probe_host_fn is not None:
            return self._probe_host_fn(target)
        return probe_ssh_host_reachable(target, timeout_s=timeout_s, lang=self._lang)

    def _local_port(self) -> int:
        try:
            port = int(self._local_port_getter())
            return port if port > 0 else self.default_local_port
        except Exception:
            return self.default_local_port

    def target_key(self, target: dict[str, Any]) -> str:
        return target_key(target, default_remote_port=self.default_remote_port)

    def _emit_change(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self.summary())
            except Exception as exc:  # noqa: BLE001
                self._log("tunnel listener error:", exc)

    def _emit_transition(self, target: dict[str, Any], connected: bool, detail: str) -> None:
        if self._on_transition is not None:
            try:
                self._on_transition(copy.deepcopy(target), bool(connected), str(detail or ""))
            except Exception as exc:  # noqa: BLE001
                self._log("tunnel transition callback error:", exc)

    def _make_runner(self, target: dict[str, Any]) -> TunnelTarget:
        key = self.target_key(target)
        err_box = self._stderr_boxes.setdefault(key, {"first_line": ""})

        def _probe() -> bool:
            lp = self._local_port()
            if not self._local_health_fn(lp):
                return False
            return bool(self._remote_probe_fn(target, lp))

        def _spawn(reverse_args: list[str]) -> Any:
            err_box["first_line"] = ""
            cmd = [
                resolve_ssh_exe(),
                "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=8",
                "-o", "StrictHostKeyChecking=accept-new",
            ]
            key_path = str(target.get("key") or "").strip()
            if key_path:
                cmd += ["-i", str(Path(key_path).expanduser())]
            cmd += [*reverse_args[:-1], "--", reverse_args[-1]]
            if self._spawn_fn is not None:
                return self._spawn_fn(cmd)
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                close_fds=True,
                creationflags=CREATE_NO_WINDOW,
            )
            threading.Thread(
                target=_drain_first_stderr_line,
                args=(proc.stderr, err_box),
                name="tunnel-stderr-drain",
                daemon=True,
            ).start()
            return proc

        def _matches(cmdline: str) -> bool:
            return matches_tunnel_cmdline_args(
                cmdline,
                target,
                self._local_port(),
                default_remote_port=self.default_remote_port,
                remote_bind=self.remote_bind,
            )

        spec = {
            "host": target_connection(target),
            "port": int(target.get("port", 22) or 22),
            "remote_port": int(target.get("remote_port", self.default_remote_port) or self.default_remote_port),
            "local_host": "127.0.0.1",
            "local_port": self._local_port(),
        }
        return TunnelTarget(
            spec,
            probe=_probe,
            spawn=_spawn,
            matches=_matches,
            params=self._params,
            remote_bind=self.remote_bind,
            log=self._log,
        )

    def sync_targets(self, targets: list[dict[str, Any]]) -> None:
        """同步配置中的目标列表，为新目标建立 runner，并在锁外停止被移除目标的 OWNED 进程。"""
        with self._lock:
            self._targets = [copy.deepcopy(t) for t in targets if isinstance(t, dict)]
            active_keys: set[str] = set()
            for t in self._targets:
                key = self.target_key(t)
                active_keys.add(key)
                if key not in self._runners:
                    self._runners[key] = self._make_runner(t)
                else:
                    self._runners[key].target["local_port"] = self._local_port()
                self._states.setdefault(
                    key,
                    {
                        "name": t.get("name") or t.get("host") or key,
                        "connected": False,
                        "state": STATE_NONE,
                        "last_error": "",
                        "enabled": bool(t.get("enabled", True)),
                    },
                )
                self._states[key]["name"] = t.get("name") or t.get("host") or key
                self._states[key]["enabled"] = bool(t.get("enabled", True))
            stale_runners: list[TunnelTarget] = []
            for stale in list(self._runners):
                if stale not in active_keys:
                    runner = self._runners.pop(stale, None)
                    if runner is not None:
                        stale_runners.append(runner)
                    self._states.pop(stale, None)
                    self._wanted.pop(stale, None)
                    self._stderr_boxes.pop(stale, None)
        for runner in stale_runners:
            try:
                runner.stop_owned_only()
            except Exception as exc:  # noqa: BLE001
                self._log("stale tunnel runner stop failed:", exc)
        self._emit_change()

    def seed_wanted(self, auto_connect: bool) -> None:
        """按“自动连接”开关播种目标的期望在线意图。

        - `auto_connect=True`：所有已启用且填写了 host 的目标标为 `wanted=True`；
        - `auto_connect=False`：取消未连接目标的自动拉起意图（不强行掐断当前已手动连上的隧道）。
        """
        with self._lock:
            for t in self._targets:
                if not str(t.get("host") or "").strip():
                    continue
                key = self.target_key(t)
                if auto_connect and t.get("enabled", True):
                    self._wanted[key] = True
                elif not auto_connect:
                    is_conn = bool((self._states.get(key) or {}).get("connected"))
                    if not is_conn:
                        self._wanted[key] = False

    def wake(self) -> None:
        """立即唤醒后台监控循环执行新一轮探活/自愈（保存目标、切换自动连接或退出时调用）。"""
        self._wake_event.set()

    def _find_target_by_key(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            for t in self._targets:
                if self.target_key(t) == key:
                    return copy.deepcopy(t)
        return None

    def connect_target(
        self,
        target: dict[str, Any],
        *,
        wait_verify_s: float = 5.0,
        announce: bool = True,
    ) -> tuple[bool, str]:
        """连接单条目标：先核对本机健康 → 尝试收养既有隧道 → 否则拉起新 SSH 并采集失败首行。"""
        key = self.target_key(target)
        host = str(target.get("host") or "").strip()
        if not host:
            return False, _vstr(self._lang, "host_empty")
        lp = self._local_port()
        if not self._local_health_fn(lp):
            msg = _vstr(self._lang, "local_down", port=lp)
            self._set_state(key, False, STATE_NONE, msg, target=target, announce=announce)
            return False, msg

        with self._lock:
            self._wanted[key] = True
            runner = self._runners.get(key)
            if runner is None:
                runner = self._make_runner(target)
                self._runners[key] = runner
            else:
                runner.target["local_port"] = lp

        # 若远端链路已通（例如收养既有进程），直接标为在线，零重复拉起
        if runner.alive():
            if runner.state == STATE_NONE:
                runner.state = STATE_ADOPTED
            self._set_state(key, True, runner.state, "", target=target, announce=announce)
            return True, _vstr(self._lang, "connected")

        ok, msg = runner.start()
        if not ok:
            self._set_state(key, False, runner.state, msg, target=target, announce=announce)
            return False, msg

        deadline = time.monotonic() + max(0.2, float(wait_verify_s))
        while time.monotonic() < deadline:
            proc = runner.proc
            if proc is not None and proc.poll() is not None:
                time.sleep(0.05)
                err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
                detail = err_first or f"ssh exited with code {proc.returncode}"
                runner.stop_owned_only()
                self._set_state(key, False, STATE_NONE, detail, target=target, announce=announce)
                return False, detail
            if runner.alive():
                self._set_state(key, True, runner.state, "", target=target, announce=announce)
                return True, _vstr(self._lang, "connected")
            time.sleep(0.25)

        err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
        detail = err_first or _vstr(self._lang, "probe_timeout")
        runner.stop_owned_only()
        self._set_state(key, False, STATE_NONE, detail, target=target, announce=announce)
        return False, detail

    def disconnect_target(
        self,
        target: dict[str, Any],
        *,
        stop_adopted: bool = True,
        local_port: int | None = None,
        clear_wanted: bool = True,
        announce: bool = True,
    ) -> None:
        """主动断开单条目标：清除自愈意图、停 OWNED，再按逐参数精确签名补停收养态。"""
        key = self.target_key(target)
        lp = int(local_port) if local_port is not None and int(local_port) > 0 else self._local_port()
        with self._lock:
            if clear_wanted:
                self._wanted[key] = False
            runner = self._runners.get(key)
            tracked = (key in self._runners) or (key in self._states)
        if runner is not None:
            runner.stop_owned_only()
            runner.fail_streak = 0
            runner.last_action = 0.0
        if stop_adopted:
            stop_adopted_processes(
                target,
                lp,
                default_remote_port=self.default_remote_port,
                remote_bind=self.remote_bind,
                process_iter_fn=self._process_iter_fn,
                log=self._log,
            )
            if runner is not None:
                runner.state = STATE_NONE
        if tracked:
            self._set_state(key, False, STATE_NONE, "", target=target, announce=announce)

    def disconnect_targets(
        self,
        targets: list[dict[str, Any]],
        *,
        stop_adopted: bool = True,
        local_port: int | None = None,
    ) -> None:
        """按显式目标快照与可选旧本地端口批量断开隧道（不受后续 sync_targets 清空影响）。"""
        for t in targets:
            if isinstance(t, dict) and str(t.get("host") or "").strip():
                self.disconnect_target(t, stop_adopted=stop_adopted, local_port=local_port)

    def connect_all_enabled(self) -> tuple[bool, str]:
        with self._lock:
            targets = [
                copy.deepcopy(t)
                for t in self._targets
                if t.get("enabled", True) and str(t.get("host") or "").strip()
            ]
        if not targets:
            return False, _vstr(self._lang, "no_enabled")
        errors: list[str] = []
        for t in targets:
            ok, detail = self.connect_target(t)
            if not ok:
                errors.append(f"{t.get('name') or t.get('host')}: {detail}")
        if errors:
            return False, "；".join(errors) if self._lang == "zh" else "; ".join(errors)
        return True, _vstr(self._lang, "all_connected", count=len(targets))

    def disconnect_all(self, *, stop_adopted: bool = True, local_port: int | None = None) -> None:
        with self._lock:
            targets = [copy.deepcopy(t) for t in self._targets]
        self.disconnect_targets(targets, stop_adopted=stop_adopted, local_port=local_port)

    def probe_and_heal_once(self, *, auto_heal: bool = True, announce: bool = True) -> dict[str, Any]:
        """后台巡检单轮：
        - `wanted` 且已启用目标：首次尚未拉起时直接 `connect_target()`（免去首轮 3×interval 盲等），
          已运行/已尝试过则走 `TunnelTarget.monitor_once()`（防抖 + 指数退避自愈）；
        - 非 `wanted` 目标：执行只读探活，发现外部/既有隧道立即收养点亮在线状态，绝不擅自拉起。
        """
        with self._lock:
            pairs = [
                (
                    copy.deepcopy(t),
                    self.target_key(t),
                    self._runners.get(self.target_key(t)),
                    bool(self._wanted.get(self.target_key(t))),
                )
                for t in self._targets
                if str(t.get("host") or "").strip()
            ]
        lp = self._local_port()
        for t, key, runner, wanted in pairs:
            if runner is None:
                continue
            runner.target["local_port"] = lp
            enabled = bool(t.get("enabled", True))
            if wanted and enabled and auto_heal:
                # 首次冷启动且未曾尝试过拉起：直接连（先收养后拉起），消除 3×interval 启动延迟
                if runner.state == STATE_NONE and runner.last_action == 0.0:
                    self.connect_target(t, announce=announce)
                    continue
                if not self._local_health_fn(lp):
                    msg = _vstr(self._lang, "local_down", port=lp)
                    self._set_state(key, False, STATE_NONE, msg, target=t, announce=announce)
                    continue
                ok, msg = runner.monitor_once()
                if ok:
                    if "started" in msg:
                        # 刚触发重连，做一次快速就绪确认并采集潜在 stderr
                        self._verify_started_runner(t, key, runner, wait_verify_s=5.0, announce=announce)
                    else:
                        self._set_state(key, True, runner.state, "", target=t, announce=announce)
                else:
                    # 尚在 confirm_n 防抖期内：保持原在线态，避免单次抖动误报断线
                    if msg.startswith("unconfirmed"):
                        continue
                    err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
                    detail = err_first or msg
                    self._set_state(key, False, runner.state, detail, target=t, announce=announce)
            else:
                alive = runner.alive()
                if alive:
                    if runner.state == STATE_NONE:
                        runner.state = STATE_ADOPTED
                    self._set_state(key, True, runner.state, "", target=t, announce=announce)
                else:
                    if runner.state == STATE_ADOPTED:
                        runner.state = STATE_NONE
                    self._set_state(key, False, STATE_NONE, "", target=t, announce=announce)
        return self.summary()

    def _verify_started_runner(
        self,
        target: dict[str, Any],
        key: str,
        runner: TunnelTarget,
        *,
        wait_verify_s: float = 5.0,
        announce: bool = True,
    ) -> None:
        deadline = time.monotonic() + max(0.2, float(wait_verify_s))
        while time.monotonic() < deadline:
            proc = runner.proc
            if proc is not None and proc.poll() is not None:
                time.sleep(0.05)
                err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
                detail = err_first or f"ssh exited with code {proc.returncode}"
                runner.stop_owned_only()
                self._set_state(key, False, STATE_NONE, detail, target=target, announce=announce)
                return
            if runner.alive():
                self._set_state(key, True, runner.state, "", target=target, announce=announce)
                return
            time.sleep(0.25)
        err_first = (self._stderr_boxes.get(key) or {}).get("first_line", "")
        detail = err_first or _vstr(self._lang, "probe_timeout")
        runner.stop_owned_only()
        self._set_state(key, False, STATE_NONE, detail, target=target, announce=announce)

    def run_monitor_loop(
        self,
        stop_event: threading.Event,
        *,
        interval_getter: Callable[[], int],
        auto_connect_getter: Callable[[], bool],
        initial_wait_local_s: float = 3.0,
    ) -> None:
        """统一后台监控主循环：**先立即执行首轮探测/连接，再按间隔等待**，支持 `wake()` 随时插队。

        启动时先短等本机服务就绪（至多 `initial_wait_local_s` 秒，就绪即提前结束等待），
        随后播种 `seed_wanted(auto_connect)` 并立即执行第一轮 `probe_and_heal_once()`：
          * 已有运行中隧道 → 秒级自动收养并点亮角标；
          * 开启“启动时自动连接” → 秒级自动拉起，无 60 秒冷等窗口。
        """
        if initial_wait_local_s > 0:
            deadline = time.monotonic() + float(initial_wait_local_s)
            while not stop_event.is_set() and time.monotonic() < deadline:
                if self._local_health_fn(self._local_port()):
                    break
                if stop_event.wait(0.2):
                    return

        if stop_event.is_set():
            return

        try:
            self.seed_wanted(bool(auto_connect_getter()))
        except Exception as exc:  # noqa: BLE001
            self._log("seed_wanted error:", exc)

        while not stop_event.is_set():
            self._wake_event.clear()
            try:
                self.probe_and_heal_once(auto_heal=True, announce=True)
            except Exception as exc:  # noqa: BLE001
                self._log("tunnel monitor probe error:", exc)
            try:
                interval = max(10, int(interval_getter()))
            except (TypeError, ValueError):
                interval = 60
            # 可被 wake() 秒级唤醒，同时兼顾仅 set stop_event 时的 <= 1s 退出响应
            deadline = time.monotonic() + float(interval)
            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self._wake_event.wait(min(1.0, remaining)):
                    self._wake_event.clear()
                    break

    def _set_state(
        self,
        key: str,
        connected: bool,
        state: str,
        last_error: str,
        *,
        target: dict[str, Any] | None = None,
        announce: bool = True,
    ) -> None:
        changed = False
        flipped = False
        with self._lock:
            entry = self._states.setdefault(
                key,
                {
                    "name": key,
                    "connected": False,
                    "state": STATE_NONE,
                    "last_error": "",
                    "enabled": True,
                },
            )
            prev_connected = bool(entry.get("connected", False))
            new_connected = bool(connected)
            if (
                prev_connected != new_connected
                or entry.get("state") != state
                or entry.get("last_error") != last_error
            ):
                entry["connected"] = new_connected
                entry["state"] = state
                entry["last_error"] = last_error
                changed = True
            flipped = prev_connected != new_connected
        if changed:
            self._emit_change()
        if flipped and announce:
            t_obj = target or self._find_target_by_key(key) or {"name": key, "host": ""}
            self._emit_transition(t_obj, bool(connected), last_error)

    def any_online(self) -> bool:
        with self._lock:
            return any(bool(v.get("connected")) for v in self._states.values())

    def summary(self) -> dict[str, Any]:
        with self._lock:
            local_keys = list(self._local_keys)
            agent_keys = list(self._agent_keys)
            items = []
            for t in self._targets:
                key = self.target_key(t)
                st = self._states.get(key) or {}
                key_path = str(t.get("key") or "").strip()
                items.append(
                    {
                        "key": key,
                        "name": t.get("name") or t.get("host") or key,
                        "host": t.get("host") or "",
                        "user": t.get("user") or "",
                        "port": int(t.get("port", 22) or 22),
                        "remote_port": int(t.get("remote_port", self.default_remote_port) or self.default_remote_port),
                        "key_path": key_path,
                        "has_key": target_has_key(t, local_keys=local_keys, agent_keys=agent_keys),
                        "enabled": bool(t.get("enabled", True)),
                        "wanted": bool(self._wanted.get(key, False)),
                        "connected": bool(st.get("connected", False)),
                        "state": st.get("state", STATE_NONE),
                        "last_error": st.get("last_error", ""),
                    }
                )
            online = sum(1 for item in items if item["connected"])
            enabled_total = sum(1 for item in items if item["enabled"] and str(item["host"]).strip())
            return {
                "online": online,
                "total": len(items),
                "enabled_total": enabled_total,
                "any_online": online > 0,
                "local_keys": [Path(p).name for p in local_keys],
                "local_key_paths": local_keys,
                "agent_keys_count": len(agent_keys),
                "items": items,
            }
