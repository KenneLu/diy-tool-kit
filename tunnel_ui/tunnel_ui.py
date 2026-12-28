# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tunnel_ui | TEMPLATE-VER: 1.1.0
"""tunnel_ui｜统一 SSH 反向隧道交互（OpenSSH 方案）：设置页 + 主机发现导入弹窗 + 托盘子菜单。

基于 OpenSSH（`~/.ssh/config`、`~/.ssh` 私钥、Windows OpenSSH Agent 与 `ssh.exe`）融合
`reme-helper` 的状态总览体验与 `usb-switch-panel` 的高效内联编辑：
  1. 设置页组件 `TunnelTabFrame(ttk.Frame)`：
     - 顶部多列状态总览表（状态 `●/○`、启用 `☑/☐`、名称、SSH 连接、远端端口、密钥状态）；
     - 工具条：新增 / 发现 SSH 主机… / 删除 / 立即检测 / 扫描密钥，右侧回显 OpenSSH 私钥与 Agent 摘要；
     - 下方双列紧凑内联表单：无需二级弹窗即可修改并保存目标、直连/断开、查看失败首行错误；
     - 底部行为栏：直接在隧道页切换“启动时自动连接已启用隧道”与“巡检间隔”，修改后即刻生效；
     - 线程契约：所有后台动作仅通过调用方注入的 `on_ui_post` 封送回唯一 Tk UI 线程，绝不跨线程调用 `.after()`；
       提供非侵入式 `refresh_status_only()`，后台状态刷新绝不覆盖用户正在表单中编辑的草稿。
  2. OpenSSH 主机发现导入弹窗 `run_discover_hosts_dialog(...)`：
     - 解析 `~/.ssh/config` 非通配主机（跳过 Git 托管域名、标出已存在目标）；
     - 支持用户按需点击「测试免密连通性」并发执行只读 `BatchMode=yes` 探测并自动勾选可直连主机；
     - 支持一键导入为可连接隧道目标，并可勾选导入后立即连接。
  3. 托盘子菜单构建器 `build_tunnel_menu_items(...)`：
     - 顶部状态摘要（只读）+ 逐条目标 `●/○` 与密钥图标直切连断 + 立即检测 + 全部连接/全部断开 +
       “启动时自动连接隧道”勾选开关 + 发现本机 SSH 主机… + 扫描本机 SSH 密钥 + 巡检间隔 + 直达设置页；
     - 所有 `pystray.MenuItem` 回调均经闭包工厂生成，严格遵守 2 参 `action(icon, item)` 与
       1 参 `checked(item)` 契约，杜绝循环默认参数 lambda 触发 `ValueError`。
"""
from __future__ import annotations

import concurrent.futures
import copy
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

try:
    from template.tunnel_kit import (
        PROBE_INTERVAL_CHOICES,
        STATE_ADOPTED,
        STATE_OWNED,
        probe_ssh_host_reachable,
        scan_ssh_config_hosts,
        target_key,
        validate_targets,
    )
except ImportError:
    from tunnel_kit import (  # type: ignore[no-redef]
        PROBE_INTERVAL_CHOICES,
        STATE_ADOPTED,
        STATE_OWNED,
        probe_ssh_host_reachable,
        scan_ssh_config_hosts,
        target_key,
        validate_targets,
    )

STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "col_status": "状态",
        "col_enabled": "启用",
        "col_name": "名称",
        "col_connection": "SSH 连接",
        "col_remote_port": "远端端口",
        "col_key": "密钥",
        "state_online": "● 在线",
        "state_offline": "○ 离线",
        "state_online_owned": "已连接（本工具托管）",
        "state_online_adopted": "已连接（已自动检测并接管既有隧道）",
        "host_unset": "（未填写主机）",
        "key_default_found": "🔑 ~/.ssh（{count}）",
        "key_missing": "⚠ 无密钥",
        "keys_label_found": "本机密钥：{keys}",
        "keys_label_found_agent": "本机密钥：{keys}（Agent +{agent}）",
        "keys_label_agent_only": "OpenSSH Agent 已加载 {agent} 把密钥",
        "keys_label_none": "本机密钥：未发现（~/.ssh）",
        "btn_add": "＋ 新增",
        "btn_discover": "发现 SSH 主机…",
        "btn_delete": "删除",
        "btn_probe_now": "立即检测",
        "btn_scan_keys": "扫描密钥",
        "btn_browse": "浏览…",
        "btn_save": "保存目标",
        "btn_connect": "立即连接",
        "btn_disconnect": "断开",
        "editor_title": "选中目标配置与控制",
        "lbl_name": "名称",
        "lbl_user": "用户名",
        "lbl_host": "主机 / IP",
        "lbl_ssh_port": "SSH 端口",
        "lbl_remote_port": "远端转发端口",
        "lbl_key": "私钥路径",
        "lbl_enabled": "启用此目标",
        "lbl_auto_connect": "启动时自动连接已启用的隧道",
        "lbl_probe_interval": "巡检间隔",
        "hint_default": "基于 OpenSSH 方案：留空私钥将自动使用 ~/.ssh 默认密钥或 OpenSSH Agent；带口令私钥请先用 ssh-add 加载。",
        "hint_empty_targets": "尚未配置隧道目标：点击上方「发现 SSH 主机…」可从 OpenSSH 配置（~/.ssh/config）一键导入，或点「＋ 新增」手动填写。",
        "confirm_delete_title": "删除隧道目标",
        "confirm_delete_body": "确定删除隧道目标「{name}」（{host}）？\n不会影响虚拟机本身。",
        "err_title": "隧道配置错误",
        "msg_saved": "隧道目标已保存，正在后台检测状态…",
        "msg_deleted": "已删除目标「{name}」",
        "msg_connecting": "正在连接 {name} 隧道…",
        "msg_connected": "{name} 隧道已连接",
        "msg_disconnected": "{name} 隧道已断开",
        "msg_connect_failed": "{name} 连接失败：{detail}",
        "msg_probing": "正在检测全部隧道状态…",
        "msg_probe_done": "隧道检测完成：{online}/{total} 已连接",
        "msg_scanning_keys": "正在扫描 OpenSSH 密钥…",
        "msg_keys_found": "已扫描 OpenSSH 密钥：{keys}",
        "msg_keys_none": "未在 ~/.ssh 或 OpenSSH Agent 发现可用私钥，请在下方手动选择私钥路径",
        "msg_auto_connect_on": "已开启“启动时自动连接隧道”，正在后台检测并连接…",
        "msg_auto_connect_off": "已关闭“启动时自动连接隧道”",
        "msg_interval_saved": "巡检间隔已设为 {interval}",
        "msg_select_target": "请先新增或选中一个隧道目标",
        "msg_imported": "已导入 {count} 个 SSH 隧道目标",
        "msg_imported_connecting": "已导入 {count} 个 SSH 隧道目标，正在后台连接…",
        "discover_title": "从 OpenSSH 配置发现主机",
        "discover_desc": "读取本机 OpenSSH 配置（~/.ssh/config，自动过滤 Git 托管域名与通配段）。点击行可切换勾选，或先测试免密连通性再一键导入：",
        "discover_col_pick": "选",
        "discover_col_reach": "免密连通性",
        "discover_exists": "已存在",
        "discover_untested": "未测试",
        "discover_testing": "测试中…",
        "discover_ok": "✓ 可直连",
        "discover_fail": "✗ {detail}",
        "discover_empty": "未在 ~/.ssh/config 发现可导入的非 Git 主机。请先在 ~/.ssh/config 中配置主机别名，或返回点击「＋ 新增」手动添加。",
        "discover_connect_after": "导入后立即连接已选目标",
        "discover_btn_test": "测试免密连通性",
        "discover_btn_refresh": "刷新",
        "discover_btn_import": "一键导入选中项",
        "discover_btn_cancel": "取消",
        "discover_status_found": "从 ~/.ssh/config 发现 {total} 台主机（可导入 {avail} 台）。点击行切换勾选，或先点「测试免密连通性」。",
        "discover_status_testing": "正在并发测试 {count} 台主机的 OpenSSH 免密连通性…",
        "discover_status_tested": "连通性测试完成：{ok}/{total} 台免密可直连（已自动勾选可直连主机）",
        "discover_status_none_selected": "请至少勾选一台可导入的主机",
        "menu_summary_empty": "状态：尚未配置目标",
        "menu_summary": "状态：{online}/{total} 已连接 · 本机密钥 {keys}",
        "menu_empty": "（尚未配置目标）",
        "menu_online": "已连接",
        "menu_offline": "未连接",
        "menu_no_key": "无密钥",
        "menu_probe_now": "立即检测全部隧道",
        "menu_connect_all": "全部连接",
        "menu_disconnect_all": "全部断开",
        "menu_auto_connect": "启动时自动连接隧道",
        "menu_discover_hosts": "发现本机 SSH 主机…",
        "menu_scan_keys": "扫描本机 SSH 密钥",
        "menu_interval": "巡检间隔",
        "menu_manage": "管理隧道目标…",
        "interval_20": "20 秒",
        "interval_60": "1 分钟",
        "interval_300": "5 分钟",
        "interval_600": "10 分钟",
        "interval_900": "15 分钟",
        "interval_1800": "30 分钟",
        "interval_3600": "1 小时",
    },
    "en": {
        "col_status": "Status",
        "col_enabled": "On",
        "col_name": "Name",
        "col_connection": "SSH Target",
        "col_remote_port": "Remote Port",
        "col_key": "Key",
        "state_online": "● Online",
        "state_offline": "○ Offline",
        "state_online_owned": "Connected (managed by this tool)",
        "state_online_adopted": "Connected (auto-detected existing tunnel)",
        "host_unset": "(host not set)",
        "key_default_found": "🔑 ~/.ssh ({count})",
        "key_missing": "⚠ No key",
        "keys_label_found": "Local keys: {keys}",
        "keys_label_found_agent": "Local keys: {keys} (Agent +{agent})",
        "keys_label_agent_only": "OpenSSH Agent: {agent} key(s)",
        "keys_label_none": "Local keys: none found (~/.ssh)",
        "btn_add": "+ Add",
        "btn_discover": "Discover SSH Hosts…",
        "btn_delete": "Delete",
        "btn_probe_now": "Check Now",
        "btn_scan_keys": "Scan Keys",
        "btn_browse": "Browse…",
        "btn_save": "Save Target",
        "btn_connect": "Connect",
        "btn_disconnect": "Disconnect",
        "editor_title": "Selected Target Configuration & Control",
        "lbl_name": "Name",
        "lbl_user": "Username",
        "lbl_host": "Host / IP",
        "lbl_ssh_port": "SSH Port",
        "lbl_remote_port": "Remote Port",
        "lbl_key": "Private Key",
        "lbl_enabled": "Enable this target",
        "lbl_auto_connect": "Auto-connect enabled tunnels on startup",
        "lbl_probe_interval": "Probe Interval",
        "hint_default": "OpenSSH mode: leave key empty to use ~/.ssh default keys or OpenSSH Agent; load passphrase keys via ssh-add first.",
        "hint_empty_targets": "No targets configured yet: click \"Discover SSH Hosts…\" to import from OpenSSH (~/.ssh/config), or click \"+ Add\".",
        "confirm_delete_title": "Delete Tunnel Target",
        "confirm_delete_body": "Delete tunnel target \"{name}\" ({host})?\nThe remote VM itself is not affected.",
        "err_title": "Invalid Tunnel Config",
        "msg_saved": "Tunnel target saved; checking status in background…",
        "msg_deleted": "Deleted target \"{name}\"",
        "msg_connecting": "Connecting tunnel {name}…",
        "msg_connected": "{name} tunnel connected",
        "msg_disconnected": "{name} tunnel disconnected",
        "msg_connect_failed": "{name} failed: {detail}",
        "msg_probing": "Checking all tunnels…",
        "msg_probe_done": "Tunnel check complete: {online}/{total} online",
        "msg_scanning_keys": "Scanning OpenSSH keys…",
        "msg_keys_found": "OpenSSH keys found: {keys}",
        "msg_keys_none": "No SSH keys found in ~/.ssh or OpenSSH Agent; pick a private key path below",
        "msg_auto_connect_on": "Auto-connect on startup enabled; checking tunnels…",
        "msg_auto_connect_off": "Auto-connect on startup disabled",
        "msg_interval_saved": "Probe interval set to {interval}",
        "msg_select_target": "Add or select a tunnel target first",
        "msg_imported": "Imported {count} SSH tunnel target(s)",
        "msg_imported_connecting": "Imported {count} SSH tunnel target(s); connecting in background…",
        "discover_title": "Discover Hosts from OpenSSH Config",
        "discover_desc": "Reads local OpenSSH config (~/.ssh/config, filtering Git hosts and wildcards). Click rows to toggle selection, or test passwordless SSH reachability before importing:",
        "discover_col_pick": "Pick",
        "discover_col_reach": "Reachability",
        "discover_exists": "Exists",
        "discover_untested": "Not tested",
        "discover_testing": "Testing…",
        "discover_ok": "✓ Reachable",
        "discover_fail": "✗ {detail}",
        "discover_empty": "No new non-Git hosts found in ~/.ssh/config. Add hosts to ~/.ssh/config or click \"+ Add\" manually.",
        "discover_connect_after": "Connect imported target(s) immediately",
        "discover_btn_test": "Test Passwordless SSH",
        "discover_btn_refresh": "Refresh",
        "discover_btn_import": "Import Selected",
        "discover_btn_cancel": "Cancel",
        "discover_status_found": "Found {total} host(s) in ~/.ssh/config ({avail} importable). Click rows to toggle or test passwordless SSH first.",
        "discover_status_testing": "Testing passwordless OpenSSH reachability for {count} host(s)…",
        "discover_status_tested": "Reachability test finished: {ok}/{total} reachable (auto-selected reachable hosts)",
        "discover_status_none_selected": "Select at least one importable host first",
        "menu_summary_empty": "Status: no targets configured",
        "menu_summary": "Status: {online}/{total} online · {keys} local key(s)",
        "menu_empty": "(No targets configured)",
        "menu_online": "Online",
        "menu_offline": "Offline",
        "menu_no_key": "No key",
        "menu_probe_now": "Check All Tunnels Now",
        "menu_connect_all": "Connect All",
        "menu_disconnect_all": "Disconnect All",
        "menu_auto_connect": "Auto-connect Tunnels on Startup",
        "menu_discover_hosts": "Discover Local SSH Hosts…",
        "menu_scan_keys": "Scan Local SSH Keys",
        "menu_interval": "Probe Interval",
        "menu_manage": "Manage Tunnel Targets…",
        "interval_20": "20 sec",
        "interval_60": "1 min",
        "interval_300": "5 min",
        "interval_600": "10 min",
        "interval_900": "15 min",
        "interval_1800": "30 min",
        "interval_3600": "1 hour",
    },
}

_DEFAULT_THEME_COLORS: dict[str, str] = {
    "muted": "#64748b",
    "ok": "#15803d",
    "error": "#dc2626",
    "warn": "#b45309",
    "accent": "#2563eb",
    "offline": "#475569",
    "exists": "#94a3b8",
    "idle": "#334155",
}


def _resolve_theme_colors(theme_colors: dict[str, str] | None) -> dict[str, str]:
    merged = dict(_DEFAULT_THEME_COLORS)
    if theme_colors:
        for k, v in theme_colors.items():
            if v:
                merged[k] = str(v)
        if "offline" not in theme_colors and "muted" in theme_colors:
            merged["offline"] = merged["muted"]
        if "idle" not in theme_colors and "muted" in theme_colors:
            merged["idle"] = merged["muted"]
        if "exists" not in theme_colors and "muted" in theme_colors:
            merged["exists"] = merged["muted"]
    return merged


def _s(lang: str, key: str, **kwargs: Any) -> str:
    table = STRINGS.get(lang) or STRINGS["zh"]
    raw = table.get(key) or STRINGS["zh"].get(key, key)
    return raw.format(**kwargs) if kwargs else raw


def format_interval(seconds: int, lang: str = "zh") -> str:
    """格式化巡检周期档位文案。"""
    sec = int(seconds)
    k = f"interval_{sec}"
    table = STRINGS.get(lang) or STRINGS["zh"]
    if k in table:
        return table[k]
    return f"{sec} 秒" if lang == "zh" else f"{sec} sec"


def format_tunnel_summary(summary: dict[str, Any], lang: str = "zh") -> str:
    """生成托盘顶部只读隧道状态摘要行。"""
    total = int(summary.get("total", 0))
    if total <= 0:
        return _s(lang, "menu_summary_empty")
    online = int(summary.get("online", 0))
    keys = len(summary.get("local_keys") or [])
    return _s(lang, "menu_summary", online=online, total=total, keys=keys)


def menu_signature_part(
    tunnel_manager: Any,
    *,
    auto_connect: bool = False,
    probe_interval: int = 60,
) -> tuple[Any, ...]:
    """返回可嵌入应用 `_menu_signature()` 的隧道状态签名元组（全量覆盖目标、密钥、自动连接与周期）。"""
    summary = tunnel_manager.summary() if tunnel_manager is not None else {}
    items = summary.get("items") or []
    return (
        tuple(
            (
                item.get("key", ""),
                bool(item.get("connected", False)),
                bool(item.get("enabled", True)),
                bool(item.get("has_key", False)),
                str(item.get("name", "")),
            )
            for item in items
        ),
        tuple(summary.get("local_keys") or ()),
        bool(auto_connect),
        int(probe_interval),
    )


def merge_discovered_targets(
    existing_targets: list[dict[str, Any]],
    selected_candidates: list[dict[str, Any]],
    *,
    default_remote_port: int = 22380,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将勾选的 OpenSSH 候选主机合入现有 targets 列表，去重并返回 `(merged, newly_added)`。"""
    merged = [copy.deepcopy(t) for t in (existing_targets or []) if isinstance(t, dict)]
    seen = {
        (
            str(t.get("host") or "").strip().lower(),
            int(t.get("port", 22) or 22),
            int(t.get("remote_port", default_remote_port) or default_remote_port),
        )
        for t in merged
        if str(t.get("host") or "").strip()
    }
    added: list[dict[str, Any]] = []
    for cand in selected_candidates:
        host = str(cand.get("host") or "").strip()
        if not host:
            continue
        port = max(1, min(65535, int(cand.get("port", 22) or 22)))
        rport = max(1, min(65535, int(cand.get("remote_port", default_remote_port) or default_remote_port)))
        ident = (host.lower(), port, rport)
        if ident in seen:
            continue
        seen.add(ident)
        entry = {
            "name": str(cand.get("name") or host).strip() or host,
            "user": str(cand.get("user") or "").strip(),
            "host": host,
            "port": port,
            "key": str(cand.get("key") or "").strip(),
            "remote_port": rport,
            "enabled": True,
        }
        merged.append(entry)
        added.append(copy.deepcopy(entry))
    return merged, added


def run_discover_hosts_dialog(
    parent: tk.Misc,
    *,
    tunnel_manager: Any,
    existing_targets: list[dict[str, Any]],
    default_remote_port: int = 22380,
    on_ui_post: Callable[[Callable[[], None]], None] | None = None,
    on_apply_icon: Callable[[tk.Misc], None] | None = None,
    theme_colors: dict[str, str] | None = None,
    lang: str = "zh",
) -> dict[str, Any] | None:
    """模态 OpenSSH 主机发现与勾选导入对话框。

    返回 `{"imported": [target_dict, ...], "connect_now": bool}`，取消或无导入返回 `None`。
    必须在 Tk UI 线程调用；免密连通性测试在后台线程池并发执行并通过 `on_ui_post` 回传结果。
    """
    lang_code = lang if lang in STRINGS else "zh"
    colors = _resolve_theme_colors(theme_colors)
    ui_thread_id = threading.get_ident()

    def _tr(key: str, **kwargs: Any) -> str:
        return _s(lang_code, key, **kwargs)

    dlg = tk.Toplevel(parent)
    dlg.title(_tr("discover_title"))
    dlg.geometry("680x400")
    dlg.minsize(600, 340)
    try:
        if parent.winfo_viewable():
            dlg.transient(parent)
    except tk.TclError:
        pass
    if on_apply_icon is not None:
        try:
            on_apply_icon(dlg)
        except Exception:
            pass

    def _post_dlg(fn: Callable[[], None]) -> None:
        def _safe() -> None:
            try:
                if not dlg.winfo_exists():
                    return
            except tk.TclError:
                return
            fn()

        if on_ui_post is not None:
            on_ui_post(_safe)
        elif threading.get_ident() == ui_thread_id:
            try:
                if dlg.winfo_exists():
                    dlg.after_idle(_safe)
            except tk.TclError:
                pass

    body = ttk.Frame(dlg, padding=(14, 12))
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(1, weight=1)

    ttk.Label(body, text=_tr("discover_desc"), wraplength=640, justify="left").grid(
        row=0, column=0, sticky="w", pady=(0, 8)
    )

    table_wrap = ttk.Frame(body)
    table_wrap.grid(row=1, column=0, sticky="nsew")
    table_wrap.columnconfigure(0, weight=1)
    table_wrap.rowconfigure(0, weight=1)

    cols = ("pick", "name", "connection", "remote_port", "key", "reach")
    tree = ttk.Treeview(table_wrap, columns=cols, show="headings", height=7, selectmode="browse")
    specs = (
        ("pick", _tr("discover_col_pick"), 54, "center"),
        ("name", _tr("col_name"), 104, "w"),
        ("connection", _tr("col_connection"), 175, "w"),
        ("remote_port", _tr("col_remote_port"), 72, "center"),
        ("key", _tr("col_key"), 102, "w"),
        ("reach", _tr("discover_col_reach"), 130, "w"),
    )
    for cid, head, width, anchor in specs:
        tree.heading(cid, text=head)
        tree.column(cid, width=width, minwidth=44, anchor=anchor, stretch=(cid in ("connection", "reach")))
    tree.tag_configure("ok", foreground=colors["ok"])
    tree.tag_configure("fail", foreground=colors["error"])
    tree.tag_configure("exists", foreground=colors["exists"])
    tree.tag_configure("idle", foreground=colors["idle"])

    vsb = ttk.Scrollbar(table_wrap, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns")

    status_var = tk.StringVar(master=dlg, value="")
    connect_now_var = tk.BooleanVar(master=dlg, value=True)
    status_lbl = ttk.Label(body, textvariable=status_var, foreground=colors["accent"], wraplength=640, justify="left")
    status_lbl.grid(row=2, column=0, sticky="w", pady=(8, 4))

    ttk.Checkbutton(body, text=_tr("discover_connect_after"), variable=connect_now_var).grid(
        row=3, column=0, sticky="w", pady=(2, 8)
    )

    btn_row = ttk.Frame(body)
    btn_row.grid(row=4, column=0, sticky="ew")

    state: dict[str, Any] = {
        "candidates": [],
        "checked": {},
        "reach": {},
        "testing": False,
        "result": None,
        "probe_gen": 0,
    }

    def _discover_candidates() -> list[dict[str, Any]]:
        if hasattr(tunnel_manager, "discover_hosts"):
            return list(tunnel_manager.discover_hosts(include_git_hosts=False))
        return scan_ssh_config_hosts(
            default_remote_port=default_remote_port,
            include_git_hosts=False,
            existing_targets=existing_targets,
        )

    def _row_values(idx: int, cand: dict[str, Any]) -> tuple[tuple[str, ...], str]:
        exists = bool(cand.get("already_configured", False))
        picked = bool(state["checked"].get(idx, False))
        pick_txt = _tr("discover_exists") if exists else ("☑" if picked else "☐")
        user = str(cand.get("user") or "").strip()
        host = str(cand.get("host") or "").strip()
        port = int(cand.get("port", 22) or 22)
        conn_txt = f"{user}@{host}:{port}" if user else f"{host}:{port}"
        key_path = str(cand.get("key") or "").strip()
        if key_path:
            key_txt = f"🔑 {Path(key_path).name}" if cand.get("has_key") else f"⚠ {Path(key_path).name}"
        elif cand.get("has_key"):
            key_txt = "🔑 ~/.ssh"
        else:
            key_txt = _tr("key_missing")

        reach_info = state["reach"].get(idx)
        if reach_info is None:
            reach_txt = _tr("discover_untested")
            tag = "exists" if exists else "idle"
        elif reach_info == "testing":
            reach_txt = _tr("discover_testing")
            tag = "exists" if exists else "idle"
        else:
            ok, detail = reach_info
            reach_txt = _tr("discover_ok") if ok else _tr("discover_fail", detail=detail)
            tag = "exists" if exists else ("ok" if ok else "fail")
        return (pick_txt, str(cand.get("name") or host), conn_txt, str(cand.get("remote_port", default_remote_port)), key_txt, reach_txt), tag

    def _render_tree() -> None:
        tree.delete(*tree.get_children())
        for idx, cand in enumerate(state["candidates"]):
            vals, tag = _row_values(idx, cand)
            tree.insert("", "end", iid=str(idx), values=vals, tags=(tag,))

    def _refresh_list() -> None:
        state["probe_gen"] += 1
        state["testing"] = False
        cands = _discover_candidates()
        state["candidates"] = cands
        state["checked"] = {i: (not bool(c.get("already_configured"))) for i, c in enumerate(cands)}
        state["reach"] = {}
        _render_tree()
        avail = sum(1 for c in cands if not c.get("already_configured"))
        if not cands:
            status_var.set(_tr("discover_empty"))
            status_lbl.configure(foreground=colors["warn"])
        else:
            status_var.set(_tr("discover_status_found", total=len(cands), avail=avail))
            status_lbl.configure(foreground=colors["accent"])
        btn_test.configure(state=("normal" if cands else "disabled"))
        btn_import.configure(state=("normal" if avail > 0 else "disabled"))

    def _toggle_iid(iid: str) -> None:
        try:
            idx = int(iid)
        except ValueError:
            return
        if not (0 <= idx < len(state["candidates"])):
            return
        if state["candidates"][idx].get("already_configured"):
            return
        state["checked"][idx] = not bool(state["checked"].get(idx, False))
        vals, tag = _row_values(idx, state["candidates"][idx])
        tree.item(iid, values=vals, tags=(tag,))

    def _on_tree_click(evt: Any) -> None:
        iid = tree.identify_row(evt.y)
        if iid:
            _toggle_iid(iid)

    def _on_tree_space(_evt: Any = None) -> None:
        sel = tree.selection()
        if sel:
            _toggle_iid(sel[0])

    tree.bind("<Button-1>", _on_tree_click)
    tree.bind("<space>", _on_tree_space)

    def _run_reachability_test() -> None:
        cands = list(state["candidates"])
        if not cands or state["testing"]:
            return
        state["testing"] = True
        state["probe_gen"] += 1
        gen = state["probe_gen"]
        for i in range(len(cands)):
            state["reach"][i] = "testing"
        _render_tree()
        btn_test.configure(state="disabled")
        status_var.set(_tr("discover_status_testing", count=len(cands)))
        status_lbl.configure(foreground=colors["accent"])

        def _probe_one(idx: int, cand: dict[str, Any]) -> tuple[int, bool, str]:
            if hasattr(tunnel_manager, "probe_host_reachable"):
                ok, detail = tunnel_manager.probe_host_reachable(cand, timeout_s=4.0)
            else:
                ok, detail = probe_ssh_host_reachable(cand, timeout_s=4.0, lang=lang_code)
            return idx, bool(ok), str(detail or "")

        def _worker() -> None:
            results: list[tuple[int, bool, str]] = []
            max_workers = max(1, min(4, len(cands)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = [pool.submit(_probe_one, i, copy.deepcopy(c)) for i, c in enumerate(cands)]
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        idx, ok, detail = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        continue
                    results.append((idx, ok, detail))

                    def _apply_one(i: int = idx, o: bool = ok, d: str = detail) -> None:
                        if state["probe_gen"] != gen:
                            return
                        state["reach"][i] = (o, d)
                        if not state["candidates"][i].get("already_configured"):
                            state["checked"][i] = o
                        if tree.exists(str(i)):
                            vals, tag = _row_values(i, state["candidates"][i])
                            tree.item(str(i), values=vals, tags=(tag,))

                    _post_dlg(_apply_one)

            ok_cnt = sum(1 for _i, o, _d in results if o)

            def _finish() -> None:
                if state["probe_gen"] != gen:
                    return
                state["testing"] = False
                btn_test.configure(state="normal")
                status_var.set(_tr("discover_status_tested", ok=ok_cnt, total=len(cands)))
                status_lbl.configure(foreground=colors["ok"] if ok_cnt > 0 else colors["warn"])

            _post_dlg(_finish)

        threading.Thread(target=_worker, name="tunnel-discover-probe", daemon=True).start()

    def _do_import() -> None:
        chosen = [
            copy.deepcopy(c)
            for i, c in enumerate(state["candidates"])
            if state["checked"].get(i) and not c.get("already_configured")
        ]
        if not chosen:
            status_var.set(_tr("discover_status_none_selected"))
            status_lbl.configure(foreground=colors["error"])
            return
        state["result"] = {
            "imported": chosen,
            "connect_now": bool(connect_now_var.get()),
        }
        dlg.destroy()

    def _cancel() -> None:
        state["probe_gen"] += 1
        state["result"] = None
        dlg.destroy()

    btn_test = ttk.Button(btn_row, text=_tr("discover_btn_test"), command=_run_reachability_test)
    btn_refresh = ttk.Button(btn_row, text=_tr("discover_btn_refresh"), command=_refresh_list)
    btn_cancel = ttk.Button(btn_row, text=_tr("discover_btn_cancel"), command=_cancel)
    btn_import = ttk.Button(btn_row, text=_tr("discover_btn_import"), command=_do_import)

    btn_test.pack(side="left", padx=(0, 6))
    btn_refresh.pack(side="left")
    btn_cancel.pack(side="right", padx=(6, 0))
    btn_import.pack(side="right")

    dlg.protocol("WM_DELETE_WINDOW", _cancel)
    dlg.bind("<Escape>", lambda _e: _cancel())

    _refresh_list()
    dlg.update_idletasks()
    try:
        if parent.winfo_viewable():
            sx = parent.winfo_rootx() + max(20, (parent.winfo_width() - dlg.winfo_width()) // 2)
            sy = parent.winfo_rooty() + max(20, (parent.winfo_height() - dlg.winfo_height()) // 3)
            dlg.geometry(f"+{sx}+{sy}")
        else:
            sx = max(0, (dlg.winfo_screenwidth() - dlg.winfo_width()) // 2)
            sy = max(0, (dlg.winfo_screenheight() - dlg.winfo_height()) // 3)
            dlg.geometry(f"+{sx}+{sy}")
    except tk.TclError:
        pass

    dlg.deiconify()
    dlg.lift()
    dlg.grab_set()
    dlg.focus_force()
    dlg.wait_window()
    return state["result"]


def build_tunnel_menu_items(
    *,
    pystray_mod: Any,
    tunnel_manager: Any,
    get_targets: Callable[[], list[dict[str, Any]]],
    get_auto_connect: Callable[[], bool],
    on_toggle_auto_connect: Callable[[bool], None],
    get_probe_interval: Callable[[], int] | None = None,
    on_set_probe_interval: Callable[[int], None] | None = None,
    on_discover_hosts: Callable[[], None] | None = None,
    on_open_settings: Callable[[], None] | None = None,
    on_notify: Callable[[str], None] | None = None,
    lang: str = "zh",
    interval_choices: tuple[int, ...] = PROBE_INTERVAL_CHOICES,
    stop_adopted: bool = True,
) -> list[Any]:
    """构造全家桶统一的托盘“VM 隧道”子菜单项列表（严格遵守 pystray 2 参/1 参回调契约）。"""
    summary = tunnel_manager.summary()
    items_meta = summary.get("items") or []
    raw_targets = list(get_targets() or [])

    def _notify(msg: str) -> None:
        if on_notify is not None:
            try:
                on_notify(msg)
            except Exception:
                pass

    def _find_raw(meta: dict[str, Any]) -> dict[str, Any]:
        for t_cfg in raw_targets:
            if (
                str(t_cfg.get("name") or "") == str(meta.get("name") or "")
                and str(t_cfg.get("host") or "") == str(meta.get("host") or "")
                and int(t_cfg.get("remote_port", 0) or 0) == int(meta.get("remote_port", 0) or 0)
            ):
                return copy.deepcopy(t_cfg)
        return copy.deepcopy(meta)

    def _make_target_action(target_cfg: dict[str, Any], connected: bool):
        def _action(_icon: Any, _item: Any) -> None:
            def _work() -> None:
                name = str(target_cfg.get("name") or target_cfg.get("host") or "VM")
                if connected:
                    tunnel_manager.disconnect_target(target_cfg, stop_adopted=stop_adopted)
                else:
                    ok, detail = tunnel_manager.connect_target(target_cfg)
                    if not ok:
                        _notify(_s(lang, "msg_connect_failed", name=name, detail=detail))

            threading.Thread(target=_work, name="tray-tunnel-toggle", daemon=True).start()

        return _action

    def _make_checked_const(flag: bool):
        def _checked(_item: Any) -> bool:
            return flag

        return _checked

    def _make_interval_action(seconds: int):
        def _action(_icon: Any, _item: Any) -> None:
            if on_set_probe_interval is not None:
                on_set_probe_interval(seconds)

        return _action

    def _make_interval_checked(seconds: int):
        def _checked(_item: Any) -> bool:
            if get_probe_interval is None:
                return False
            try:
                return int(get_probe_interval()) == seconds
            except (TypeError, ValueError):
                return False

        return _checked

    def _on_probe_now(_icon: Any, _item: Any) -> None:
        def _work() -> None:
            res = tunnel_manager.probe_and_heal_once(auto_heal=True)
            _notify(_s(lang, "msg_probe_done", online=res.get("online", 0), total=res.get("total", 0)))

        threading.Thread(target=_work, name="tray-tunnel-probe", daemon=True).start()

    def _on_connect_all(_icon: Any, _item: Any) -> None:
        def _work() -> None:
            ok, detail = tunnel_manager.connect_all_enabled()
            if not ok:
                _notify(detail)

        threading.Thread(target=_work, name="tray-tunnel-connect-all", daemon=True).start()

    def _on_disconnect_all(_icon: Any, _item: Any) -> None:
        threading.Thread(
            target=lambda: tunnel_manager.disconnect_all(stop_adopted=stop_adopted),
            name="tray-tunnel-disconnect-all",
            daemon=True,
        ).start()

    def _on_toggle_auto(_icon: Any, _item: Any) -> None:
        new_val = not bool(get_auto_connect())
        on_toggle_auto_connect(new_val)

    def _checked_auto(_item: Any) -> bool:
        return bool(get_auto_connect())

    def _on_scan_keys(_icon: Any, _item: Any) -> None:
        def _work() -> None:
            keys = tunnel_manager.scan_keys()
            if keys:
                sep = "、" if lang == "zh" else ", "
                names = sep.join(Path(p).name for p in keys)
                _notify(_s(lang, "msg_keys_found", keys=names))
            else:
                _notify(_s(lang, "msg_keys_none"))

        threading.Thread(target=_work, name="tray-tunnel-scan-keys", daemon=True).start()

    def _on_discover(_icon: Any, _item: Any) -> None:
        if on_discover_hosts is not None:
            on_discover_hosts()

    def _on_manage(_icon: Any, _item: Any) -> None:
        if on_open_settings is not None:
            on_open_settings()

    menu_items: list[Any] = [
        pystray_mod.MenuItem(format_tunnel_summary(summary, lang=lang), None, enabled=False),
        pystray_mod.Menu.SEPARATOR,
    ]

    if not items_meta:
        menu_items.append(pystray_mod.MenuItem(_s(lang, "menu_empty"), None, enabled=False))
    else:
        for meta in items_meta:
            is_conn = bool(meta.get("connected", False))
            has_key = bool(meta.get("has_key", False))
            dot = "●" if is_conn else "○"
            st_txt = _s(lang, "menu_online") if is_conn else _s(lang, "menu_offline")
            key_txt = "🔑" if has_key else f"⚠ {_s(lang, 'menu_no_key')}"
            name = str(meta.get("name") or meta.get("host") or "VM")
            label = f"{dot} {name} · {st_txt} · {key_txt}"
            raw_t = _find_raw(meta)
            has_host = bool(str(raw_t.get("host") or "").strip())
            menu_items.append(
                pystray_mod.MenuItem(
                    label,
                    _make_target_action(raw_t, is_conn),
                    checked=_make_checked_const(is_conn),
                    enabled=has_host,
                )
            )

    show_interval = get_probe_interval is not None and on_set_probe_interval is not None
    interval_items = (
        [
            pystray_mod.MenuItem(
                format_interval(sec, lang=lang),
                _make_interval_action(sec),
                checked=_make_interval_checked(sec),
                radio=True,
            )
            for sec in interval_choices
        ]
        if show_interval
        else []
    )

    menu_items.extend(
        [
            pystray_mod.Menu.SEPARATOR,
            pystray_mod.MenuItem(_s(lang, "menu_probe_now"), _on_probe_now),
            pystray_mod.MenuItem(_s(lang, "menu_connect_all"), _on_connect_all),
            pystray_mod.MenuItem(_s(lang, "menu_disconnect_all"), _on_disconnect_all),
            pystray_mod.Menu.SEPARATOR,
            pystray_mod.MenuItem(_s(lang, "menu_auto_connect"), _on_toggle_auto, checked=_checked_auto),
        ]
    )
    if on_discover_hosts is not None:
        menu_items.append(pystray_mod.MenuItem(_s(lang, "menu_discover_hosts"), _on_discover))
    menu_items.append(pystray_mod.MenuItem(_s(lang, "menu_scan_keys"), _on_scan_keys))
    if show_interval:
        menu_items.append(pystray_mod.MenuItem(_s(lang, "menu_interval"), pystray_mod.Menu(*interval_items)))
    if on_open_settings is not None:
        menu_items.extend(
            [
                pystray_mod.Menu.SEPARATOR,
                pystray_mod.MenuItem(_s(lang, "menu_manage"), _on_manage),
            ]
        )
    return menu_items


class TunnelTabFrame(ttk.Frame):
    """全家桶统一的“VM 隧道”设置分页组件（可嵌入任意 `ttk.Notebook`）。

    合并 `reme-helper` 的状态总览表 + 密钥扫描 + 自动检测与 `usb-switch-panel` 的内联快捷编辑：
      - 上半区：Treeview 状态总览（在线/离线、启用、名称、SSH 连接、远端端口、密钥）+ 快捷工具条；
      - 下半区：双列紧凑表单（即时修改保存、连接、断开、首行错误/状态提示）+ 自动连接/巡检周期栏。
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        tunnel_manager: Any,
        get_targets: Callable[[], list[dict[str, Any]]],
        on_save_targets: Callable[[list[dict[str, Any]]], None],
        default_remote_port: int = 22380,
        get_auto_connect: Callable[[], bool] | None = None,
        on_set_auto_connect: Callable[[bool], None] | None = None,
        get_probe_interval: Callable[[], int] | None = None,
        on_set_probe_interval: Callable[[int], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        on_ui_post: Callable[[Callable[[], None]], None] | None = None,
        on_apply_icon: Callable[[tk.Misc], None] | None = None,
        theme_colors: dict[str, str] | None = None,
        lang: str = "zh",
        interval_choices: tuple[int, ...] = PROBE_INTERVAL_CHOICES,
        stop_adopted: bool = True,
    ) -> None:
        super().__init__(parent)
        self.tunnel_manager = tunnel_manager
        self.get_targets = get_targets
        self.on_save_targets = on_save_targets
        self.default_remote_port = int(default_remote_port)
        self.get_auto_connect = get_auto_connect
        self.on_set_auto_connect = on_set_auto_connect
        self.get_probe_interval = get_probe_interval
        self.on_set_probe_interval = on_set_probe_interval
        self.on_status = on_status
        self.on_ui_post = on_ui_post
        self.on_apply_icon = on_apply_icon
        self._colors = _resolve_theme_colors(theme_colors)
        self.lang = lang if lang in STRINGS else "zh"
        self.interval_choices = tuple(interval_choices)
        self.stop_adopted = bool(stop_adopted)
        self._ui_thread_id = threading.get_ident()
        self._scanning_keys = False

        self.selected_index: int = 0
        self._targets_cache: list[dict[str, Any]] = []
        self._suppress_select_event = False
        self._interval_labels = [format_interval(sec, lang=self.lang) for sec in self.interval_choices]
        self._label_to_sec = dict(zip(self._interval_labels, self.interval_choices))
        self._sec_to_label = dict(zip(self.interval_choices, self._interval_labels))

        # 表单与状态变量
        self.name_var = tk.StringVar(master=self, value="")
        self.user_var = tk.StringVar(master=self, value="")
        self.host_var = tk.StringVar(master=self, value="")
        self.ssh_port_var = tk.StringVar(master=self, value="22")
        self.remote_port_var = tk.StringVar(master=self, value=str(self.default_remote_port))
        self.key_var = tk.StringVar(master=self, value="")
        self.enabled_var = tk.BooleanVar(master=self, value=True)
        self.auto_connect_var = tk.BooleanVar(master=self, value=False)
        self.interval_var = tk.StringVar(master=self, value=self._sec_to_label.get(60, self._interval_labels[0]))
        self.keys_summary_var = tk.StringVar(master=self, value="")
        self.detail_var = tk.StringVar(master=self, value=_s(self.lang, "hint_default"))

        self._build_ui()
        self.refresh()

    def _tr(self, key: str, **kwargs: Any) -> str:
        return _s(self.lang, key, **kwargs)

    def _emit_status(self, message: str) -> None:
        if self.on_status is not None:
            try:
                self.on_status(message)
            except Exception:
                pass

    def _post_ui(self, fn: Callable[[], None]) -> None:
        def _safe() -> None:
            try:
                if not self.winfo_exists():
                    return
            except tk.TclError:
                return
            fn()

        if self.on_ui_post is not None:
            self.on_ui_post(_safe)
        elif threading.get_ident() == self._ui_thread_id:
            try:
                if self.winfo_exists():
                    self.after_idle(_safe)
            except tk.TclError:
                pass

    def apply_theme_colors(self, theme_colors: dict[str, str] | None) -> None:
        """动态更新前景色方案（浅色/深色主题切换时调用，不重置表单草稿）。"""
        self._colors = _resolve_theme_colors(theme_colors)
        try:
            if not self.winfo_exists():
                return
            self.tree.tag_configure("online", foreground=self._colors["ok"])
            self.tree.tag_configure("offline", foreground=self._colors["offline"])
            self.tree.tag_configure("error", foreground=self._colors["error"])
            summary = self.tunnel_manager.summary()
            self._refresh_policy_and_keys(summary)
            self._update_detail_for_selected(summary)
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        # ---- 1. 顶部多列状态总览表 ----
        table_box = ttk.Frame(self)
        table_box.grid(row=0, column=0, sticky="nsew")
        table_box.columnconfigure(0, weight=1)
        table_box.rowconfigure(0, weight=1)

        cols = ("status", "enabled", "name", "connection", "remote_port", "key")
        self.tree = ttk.Treeview(
            table_box,
            columns=cols,
            show="headings",
            height=5,
            selectmode="browse",
        )
        col_specs = (
            ("status", self._tr("col_status"), 68, "center"),
            ("enabled", self._tr("col_enabled"), 44, "center"),
            ("name", self._tr("col_name"), 102, "w"),
            ("connection", self._tr("col_connection"), 200, "w"),
            ("remote_port", self._tr("col_remote_port"), 76, "center"),
            ("key", self._tr("col_key"), 142, "w"),
        )
        for col_id, heading, width, anchor in col_specs:
            self.tree.heading(col_id, text=heading)
            self.tree.column(col_id, width=width, minwidth=40, anchor=anchor, stretch=(col_id == "connection"))
        self.tree.tag_configure("online", foreground=self._colors["ok"])
        self.tree.tag_configure("offline", foreground=self._colors["offline"])
        self.tree.tag_configure("error", foreground=self._colors["error"])

        vsb = ttk.Scrollbar(table_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        # ---- 2. 工具条 + 本机 OpenSSH 密钥摘要 ----
        bar = ttk.Frame(self)
        bar.grid(row=1, column=0, sticky="ew", pady=(6, 8))
        bar.columnconfigure(5, weight=1)

        self.btn_add = ttk.Button(bar, text=self._tr("btn_add"), command=self._add_target)
        self.btn_discover = ttk.Button(bar, text=self._tr("btn_discover"), command=self.open_discover_dialog)
        self.btn_delete = ttk.Button(bar, text=self._tr("btn_delete"), command=self._delete_target)
        self.btn_probe = ttk.Button(bar, text=self._tr("btn_probe_now"), command=self._probe_now)
        self.btn_scan_keys = ttk.Button(bar, text=self._tr("btn_scan_keys"), command=self._scan_keys)

        self.btn_add.grid(row=0, column=0, padx=(0, 5))
        self.btn_discover.grid(row=0, column=1, padx=(0, 5))
        self.btn_delete.grid(row=0, column=2, padx=(0, 5))
        self.btn_probe.grid(row=0, column=3, padx=(0, 5))
        self.btn_scan_keys.grid(row=0, column=4, padx=(0, 8))

        self.keys_label = ttk.Label(bar, textvariable=self.keys_summary_var, foreground=self._colors["muted"])
        self.keys_label.grid(row=0, column=5, sticky="e")

        # ---- 3. 内联配置与控制卡片（双列紧凑，免二级弹窗） ----
        editor = ttk.LabelFrame(self, text=self._tr("editor_title"), padding=(10, 8))
        editor.grid(row=2, column=0, sticky="ew")
        editor.columnconfigure(1, weight=1)
        editor.columnconfigure(3, weight=1)

        ttk.Label(editor, text=self._tr("lbl_name")).grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.name_var).grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=3)
        ttk.Checkbutton(editor, text=self._tr("lbl_enabled"), variable=self.enabled_var).grid(
            row=0, column=2, columnspan=2, sticky="w", pady=3
        )

        ttk.Label(editor, text=self._tr("lbl_user")).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.user_var).grid(row=1, column=1, sticky="ew", padx=(0, 14), pady=3)
        ttk.Label(editor, text=self._tr("lbl_host")).grid(row=1, column=2, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.host_var).grid(row=1, column=3, sticky="ew", pady=3)

        ttk.Label(editor, text=self._tr("lbl_ssh_port")).grid(row=2, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.ssh_port_var, width=12).grid(row=2, column=1, sticky="w", padx=(0, 14), pady=3)
        ttk.Label(editor, text=self._tr("lbl_remote_port")).grid(row=2, column=2, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(editor, textvariable=self.remote_port_var, width=12).grid(row=2, column=3, sticky="w", pady=3)

        ttk.Label(editor, text=self._tr("lbl_key")).grid(row=3, column=0, sticky="w", padx=(0, 6), pady=3)
        key_box = ttk.Frame(editor)
        key_box.grid(row=3, column=1, columnspan=3, sticky="ew", pady=3)
        key_box.columnconfigure(0, weight=1)
        ttk.Entry(key_box, textvariable=self.key_var).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(key_box, text=self._tr("btn_browse"), command=self._browse_key).grid(row=0, column=1)

        actions = ttk.Frame(editor)
        actions.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(6, 2))
        self.btn_save = ttk.Button(actions, text=self._tr("btn_save"), command=self._save_target)
        self.btn_connect = ttk.Button(actions, text=self._tr("btn_connect"), command=self._connect_selected)
        self.btn_disconnect = ttk.Button(actions, text=self._tr("btn_disconnect"), command=self._disconnect_selected)
        self.btn_save.pack(side="left", padx=(0, 6))
        self.btn_connect.pack(side="left", padx=(0, 6))
        self.btn_disconnect.pack(side="left")

        self.detail_label = ttk.Label(
            editor,
            textvariable=self.detail_var,
            foreground=self._colors["muted"],
            wraplength=650,
            justify="left",
        )
        self.detail_label.grid(row=5, column=0, columnspan=4, sticky="w", pady=(4, 0))

        # ---- 4. 底部全局策略栏（自动连接 + 巡检间隔） ----
        if self.get_auto_connect is not None or self.get_probe_interval is not None:
            policy = ttk.Frame(self)
            policy.grid(row=3, column=0, sticky="ew", pady=(8, 0))
            if self.get_auto_connect is not None:
                ttk.Checkbutton(
                    policy,
                    text=self._tr("lbl_auto_connect"),
                    variable=self.auto_connect_var,
                    command=self._on_auto_connect_toggle,
                ).pack(side="left")
            if self.get_probe_interval is not None:
                right = ttk.Frame(policy)
                right.pack(side="right")
                ttk.Label(right, text=self._tr("lbl_probe_interval")).pack(side="left", padx=(0, 6))
                self.interval_combo = ttk.Combobox(
                    right,
                    textvariable=self.interval_var,
                    values=self._interval_labels,
                    state="readonly",
                    width=10,
                )
                self.interval_combo.pack(side="left")
                self.interval_combo.bind("<<ComboboxSelected>>", self._on_interval_selected)

    # ---------------- 数据刷新 ----------------

    def _format_row(self, target: dict[str, Any], meta: dict[str, Any] | None, local_keys: list[str]) -> tuple[tuple[str, ...], str]:
        online = bool((meta or {}).get("connected", False))
        last_error = str((meta or {}).get("last_error") or "").strip()
        status_txt = self._tr("state_online") if online else self._tr("state_offline")
        enabled_txt = "☑" if target.get("enabled", True) else "☐"
        name = str(target.get("name") or target.get("host") or "VM")
        host = str(target.get("host") or "").strip()
        user = str(target.get("user") or "").strip()
        port = int(target.get("port", 22) or 22)
        if host:
            conn_txt = f"{user}@{host}:{port}" if user else f"{host}:{port}"
        else:
            conn_txt = self._tr("host_unset")
        remote_port = str(int(target.get("remote_port", self.default_remote_port) or self.default_remote_port))
        key_path = str(target.get("key") or "").strip()
        has_key = bool((meta or {}).get("has_key", False))
        if key_path:
            key_txt = f"🔑 {Path(key_path).name}" if has_key else f"⚠ {Path(key_path).name}"
        elif local_keys:
            key_txt = self._tr("key_default_found", count=len(local_keys))
        else:
            key_txt = self._tr("key_missing")

        tag = "online" if online else ("error" if last_error else "offline")
        return (status_txt, enabled_txt, name, conn_txt, remote_port, key_txt), tag

    def _update_detail_for_selected(self, summary: dict[str, Any]) -> None:
        items = summary.get("items") or []
        if 0 <= self.selected_index < len(items):
            meta = items[self.selected_index]
            if meta.get("connected"):
                st = meta.get("state")
                if st == STATE_ADOPTED:
                    self.detail_var.set(self._tr("state_online_adopted"))
                elif st == STATE_OWNED:
                    self.detail_var.set(self._tr("state_online_owned"))
                else:
                    self.detail_var.set(self._tr("state_online"))
                self.detail_label.configure(foreground=self._colors["ok"])
                return
            err = str(meta.get("last_error") or "").strip()
            if err:
                self.detail_var.set(err)
                self.detail_label.configure(foreground=self._colors["error"])
                return
        if not items:
            self.detail_var.set(self._tr("hint_empty_targets"))
            self.detail_label.configure(foreground=self._colors["accent"])
            return
        self.detail_var.set(self._tr("hint_default"))
        self.detail_label.configure(foreground=self._colors["muted"])

    def _refresh_policy_and_keys(self, summary: dict[str, Any]) -> None:
        local_keys = list(summary.get("local_keys") or [])
        agent_cnt = int(summary.get("agent_keys_count", 0) or 0)
        if local_keys:
            sep = "、" if self.lang == "zh" else ", "
            joined = sep.join(local_keys[:3])
            if agent_cnt > 0:
                self.keys_summary_var.set(self._tr("keys_label_found_agent", keys=joined, agent=agent_cnt))
            else:
                self.keys_summary_var.set(self._tr("keys_label_found", keys=joined))
            self.keys_label.configure(foreground=self._colors["ok"])
        elif agent_cnt > 0:
            self.keys_summary_var.set(self._tr("keys_label_agent_only", agent=agent_cnt))
            self.keys_label.configure(foreground=self._colors["ok"])
        else:
            self.keys_summary_var.set(self._tr("keys_label_none"))
            self.keys_label.configure(foreground=self._colors["warn"])

        if self.get_auto_connect is not None:
            try:
                self.auto_connect_var.set(bool(self.get_auto_connect()))
            except Exception:
                pass
        if self.get_probe_interval is not None:
            try:
                sec = int(self.get_probe_interval())
                self.interval_var.set(self._sec_to_label.get(sec, format_interval(sec, lang=self.lang)))
            except Exception:
                pass

    def refresh_status_only(self) -> None:
        """仅刷新表格状态列、密钥摘要与底部状态提示，不覆盖用户正在编辑的表单内容。"""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        if len(targets) != len(self._targets_cache):
            self.refresh()
            return
        summary = self.tunnel_manager.summary()
        items = summary.get("items") or []
        local_keys = list(summary.get("local_keys") or [])
        self._targets_cache = targets
        for idx, t_cfg in enumerate(targets):
            iid = str(idx)
            if not self.tree.exists(iid):
                self.refresh()
                return
            meta = items[idx] if idx < len(items) else None
            values, tag = self._format_row(t_cfg, meta, local_keys)
            self.tree.item(iid, values=values, tags=(tag,))
        self._refresh_policy_and_keys(summary)
        self._update_detail_for_selected(summary)

    def refresh(self) -> None:
        """全量刷新列表、选中项表单、本机密钥与全局开关。"""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        self._targets_cache = targets
        summary = self.tunnel_manager.summary()
        items = summary.get("items") or []
        local_keys = list(summary.get("local_keys") or [])

        self._suppress_select_event = True
        try:
            self.tree.delete(*self.tree.get_children())
            for idx, t_cfg in enumerate(targets):
                meta = items[idx] if idx < len(items) else None
                values, tag = self._format_row(t_cfg, meta, local_keys)
                self.tree.insert("", "end", iid=str(idx), values=values, tags=(tag,))
            if targets:
                self.selected_index = max(0, min(self.selected_index, len(targets) - 1))
                iid = str(self.selected_index)
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self._load_target_into_form(targets[self.selected_index])
            else:
                self.selected_index = 0
                self._clear_form()
        finally:
            self._suppress_select_event = False

        self._refresh_policy_and_keys(summary)
        self._update_detail_for_selected(summary)

    def _clear_form(self) -> None:
        for var in (self.name_var, self.user_var, self.host_var, self.key_var):
            var.set("")
        self.ssh_port_var.set("22")
        self.remote_port_var.set(str(self.default_remote_port))
        self.enabled_var.set(True)

    def _load_target_into_form(self, target: dict[str, Any]) -> None:
        self.name_var.set(str(target.get("name") or ""))
        self.user_var.set(str(target.get("user") or ""))
        self.host_var.set(str(target.get("host") or ""))
        self.ssh_port_var.set(str(target.get("port", 22)))
        self.remote_port_var.set(str(target.get("remote_port", self.default_remote_port)))
        self.key_var.set(str(target.get("key") or ""))
        self.enabled_var.set(bool(target.get("enabled", True)))

    def _on_tree_select(self, _evt: Any = None) -> None:
        if self._suppress_select_event:
            return
        sel = self.tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        if 0 <= idx < len(self._targets_cache):
            self.selected_index = idx
            self._load_target_into_form(self._targets_cache[idx])
            self._update_detail_for_selected(self.tunnel_manager.summary())

    # ---------------- 用户交互 ----------------

    def _browse_key(self) -> None:
        init_dir = str(Path.home() / ".ssh") if (Path.home() / ".ssh").is_dir() else None
        chosen = filedialog.askopenfilename(parent=self.winfo_toplevel(), initialdir=init_dir)
        if chosen:
            self.key_var.set(chosen)

    def _add_target(self) -> None:
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        n = len(targets) + 1
        targets.append(
            {
                "name": f"VM-{n}",
                "user": "",
                "host": "",
                "port": 22,
                "key": "",
                "remote_port": self.default_remote_port,
                "enabled": True,
            }
        )
        self.selected_index = len(targets) - 1
        self.on_save_targets(targets)
        self.refresh()

    def _read_form_candidate(self) -> dict[str, Any]:
        return {
            "name": self.name_var.get().strip() or f"VM-{self.selected_index + 1}",
            "user": self.user_var.get().strip(),
            "host": self.host_var.get().strip(),
            "port": self.ssh_port_var.get().strip() or "22",
            "remote_port": self.remote_port_var.get().strip() or str(self.default_remote_port),
            "key": self.key_var.get().strip(),
            "enabled": bool(self.enabled_var.get()),
        }

    def _save_target(self, *, trigger_probe: bool = True) -> dict[str, Any] | None:
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        if not (0 <= self.selected_index < len(targets)):
            self._emit_status(self._tr("msg_select_target"))
            return None
        old_target = copy.deepcopy(targets[self.selected_index])
        candidate = self._read_form_candidate()

        # 允许保存尚未填写 host 的占位条目时退回基础端口解析；填写了 host 则走完整严格校验
        if candidate["host"]:
            proposed_non_empty = []
            for idx, item in enumerate(targets):
                row = candidate if idx == self.selected_index else item
                if str(row.get("host") or "").strip():
                    proposed_non_empty.append(row)
            try:
                validated = validate_targets(
                    proposed_non_empty,
                    default_remote_port=self.default_remote_port,
                    lang=self.lang,
                )
            except ValueError as exc:
                messagebox.showerror(self._tr("err_title"), str(exc), parent=self.winfo_toplevel())
                return None
            # 找出规范化后的当前项
            non_empty_pos = sum(
                1 for i in range(self.selected_index) if str(targets[i].get("host") or "").strip()
            )
            saved_item = validated[non_empty_pos]
        else:
            try:
                ssh_port = max(1, min(65535, int(candidate["port"])))
                remote_port = max(1, min(65535, int(candidate["remote_port"])))
            except ValueError as exc:
                messagebox.showerror(self._tr("err_title"), str(exc), parent=self.winfo_toplevel())
                return None
            saved_item = {
                "name": candidate["name"],
                "user": candidate["user"],
                "host": "",
                "port": ssh_port,
                "remote_port": remote_port,
                "key": candidate["key"],
                "enabled": bool(candidate["enabled"]),
            }

        targets[self.selected_index] = saved_item
        old_key = target_key(old_target, default_remote_port=self.default_remote_port)
        new_key = target_key(saved_item, default_remote_port=self.default_remote_port)

        self.on_save_targets(targets)
        self.refresh()
        self._emit_status(self._tr("msg_saved"))

        # 目标坐标变更时在后台静默断开旧坐标进程；并立即唤醒探测让状态秒级同步
        if str(old_target.get("host") or "").strip() and old_key != new_key:
            threading.Thread(
                target=lambda: self.tunnel_manager.disconnect_target(old_target, stop_adopted=False),
                name="tunnel-ui-stop-old",
                daemon=True,
            ).start()
        if trigger_probe and str(saved_item.get("host") or "").strip():
            if hasattr(self.tunnel_manager, "wake"):
                self.tunnel_manager.wake()
        return saved_item

    def _delete_target(self) -> None:
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        if not (0 <= self.selected_index < len(targets)):
            return
        removed = targets[self.selected_index]
        host = str(removed.get("host") or "").strip()
        name = str(removed.get("name") or host or "VM")
        if host:
            ok = messagebox.askyesno(
                self._tr("confirm_delete_title"),
                self._tr("confirm_delete_body", name=name, host=host),
                parent=self.winfo_toplevel(),
            )
            if not ok:
                return
        targets.pop(self.selected_index)
        self.selected_index = max(0, self.selected_index - 1)
        self.on_save_targets(targets)
        self.refresh()
        self._emit_status(self._tr("msg_deleted", name=name))
        if host:
            threading.Thread(
                target=lambda: self.tunnel_manager.disconnect_target(removed, stop_adopted=False),
                name="tunnel-ui-delete-stop",
                daemon=True,
            ).start()

    def _connect_selected(self) -> None:
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        if not (0 <= self.selected_index < len(targets)):
            self._emit_status(self._tr("msg_select_target"))
            return
        # 若表单有改动，先校验并保存后再直连，避免连的是旧地址
        saved = self._save_target(trigger_probe=False)
        if saved is None:
            return
        if not str(saved.get("host") or "").strip():
            msg = self._tr("host_unset")
            self.detail_var.set(msg)
            self.detail_label.configure(foreground=self._colors["error"])
            self._emit_status(msg)
            return
        name = str(saved.get("name") or saved.get("host") or "VM")
        self._emit_status(self._tr("msg_connecting", name=name))

        def _work() -> None:
            ok, detail = self.tunnel_manager.connect_target(saved)
            msg = (
                self._tr("msg_connected", name=name)
                if ok
                else self._tr("msg_connect_failed", name=name, detail=detail)
            )
            self._post_ui(lambda: (self.refresh_status_only(), self._emit_status(msg)))

        threading.Thread(target=_work, name="tunnel-ui-connect", daemon=True).start()

    def _disconnect_selected(self) -> None:
        targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        if not (0 <= self.selected_index < len(targets)):
            return
        target = copy.deepcopy(targets[self.selected_index])
        name = str(target.get("name") or target.get("host") or "VM")

        def _work() -> None:
            self.tunnel_manager.disconnect_target(target, stop_adopted=self.stop_adopted)
            msg = self._tr("msg_disconnected", name=name)
            self._post_ui(lambda: (self.refresh_status_only(), self._emit_status(msg)))

        threading.Thread(target=_work, name="tunnel-ui-disconnect", daemon=True).start()

    def _probe_now(self) -> None:
        self._emit_status(self._tr("msg_probing"))

        def _work() -> None:
            res = self.tunnel_manager.probe_and_heal_once(auto_heal=True)
            msg = self._tr("msg_probe_done", online=res.get("online", 0), total=res.get("total", 0))
            self._post_ui(lambda: (self.refresh_status_only(), self._emit_status(msg)))

        threading.Thread(target=_work, name="tunnel-ui-probe-now", daemon=True).start()

    def open_discover_dialog(self) -> None:
        """打开 OpenSSH 主机发现与勾选导入弹窗，确认后一键写入 targets 并可选立即连接。"""
        current_targets = [copy.deepcopy(t) for t in (self.get_targets() or []) if isinstance(t, dict)]
        outcome = run_discover_hosts_dialog(
            self.winfo_toplevel(),
            tunnel_manager=self.tunnel_manager,
            existing_targets=current_targets,
            default_remote_port=self.default_remote_port,
            on_ui_post=self._post_ui,
            on_apply_icon=self.on_apply_icon,
            theme_colors=self._colors,
            lang=self.lang,
        )
        if not outcome:
            return
        selected = outcome.get("imported") or []
        connect_now = bool(outcome.get("connect_now", True))
        merged, added = merge_discovered_targets(
            current_targets,
            selected,
            default_remote_port=self.default_remote_port,
        )
        if not added:
            return
        self.selected_index = len(merged) - len(added)
        self.on_save_targets(merged)
        self.refresh()

        if connect_now:
            self._emit_status(self._tr("msg_imported_connecting", count=len(added)))

            def _connect_added() -> None:
                errors: list[str] = []
                for entry in added:
                    ok, detail = self.tunnel_manager.connect_target(entry)
                    if not ok:
                        errors.append(f"{entry.get('name') or entry.get('host')}: {detail}")
                if errors:
                    sep = "；" if self.lang == "zh" else "; "
                    msg = sep.join(errors)
                else:
                    msg = self._tr("msg_imported", count=len(added))
                self._post_ui(lambda: (self.refresh_status_only(), self._emit_status(msg)))

            threading.Thread(target=_connect_added, name="tunnel-ui-import-connect", daemon=True).start()
        else:
            self._emit_status(self._tr("msg_imported", count=len(added)))
            if hasattr(self.tunnel_manager, "wake"):
                self.tunnel_manager.wake()

    def _scan_keys(self) -> None:
        if self._scanning_keys:
            return
        self._scanning_keys = True
        try:
            self.btn_scan_keys.configure(state="disabled")
        except tk.TclError:
            pass
        self._emit_status(self._tr("msg_scanning_keys"))

        def _work() -> None:
            keys: list[str] = []
            agent_cnt = 0
            try:
                if hasattr(self.tunnel_manager, "scan_keys"):
                    keys = list(self.tunnel_manager.scan_keys() or [])
                summary = self.tunnel_manager.summary()
                agent_cnt = int(summary.get("agent_keys_count", 0) or 0)
            except Exception:
                keys = []
                agent_cnt = 0

            def _done() -> None:
                self._scanning_keys = False
                try:
                    self.btn_scan_keys.configure(state="normal")
                except tk.TclError:
                    pass
                self.refresh_status_only()
                if keys or agent_cnt > 0:
                    sep = "、" if self.lang == "zh" else ", "
                    parts = [Path(p).name for p in keys]
                    if agent_cnt > 0:
                        parts.append(f"OpenSSH Agent ({agent_cnt})")
                    self._emit_status(self._tr("msg_keys_found", keys=sep.join(parts)))
                else:
                    self._emit_status(self._tr("msg_keys_none"))

            self._post_ui(_done)

        threading.Thread(target=_work, name="tunnel-ui-scan-keys", daemon=True).start()

    def _on_auto_connect_toggle(self) -> None:
        val = bool(self.auto_connect_var.get())
        if self.on_set_auto_connect is not None:
            self.on_set_auto_connect(val)
        self._emit_status(self._tr("msg_auto_connect_on" if val else "msg_auto_connect_off"))

    def _on_interval_selected(self, _evt: Any = None) -> None:
        label = self.interval_var.get()
        sec = self._label_to_sec.get(label)
        if sec is not None and self.on_set_probe_interval is not None:
            self.on_set_probe_interval(int(sec))
            self._emit_status(self._tr("msg_interval_saved", interval=label))

    # ---------------- 自检钩子 ----------------

    def verify_widgets(self) -> list[str]:
        """供消费方 `--ui-check` 校验隧道页核心控件就绪且无渲染异常。"""
        errors: list[str] = []
        try:
            self.update_idletasks()
            if not self.tree.winfo_exists():
                errors.append("tunnel treeview missing")
            if len(self.tree["columns"]) != 6:
                errors.append(f"expected 6 tunnel columns, got {len(self.tree['columns'])}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tunnel_ui verify failed: {exc}")
        return errors
