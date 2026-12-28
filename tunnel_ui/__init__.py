# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: tunnel_ui | TEMPLATE-VER: 1.1.0
"""tunnel_ui 包门面：基于 OpenSSH 的统一反向隧道设置页、主机发现导入弹窗与托盘子菜单。"""
from .tunnel_ui import (
    STRINGS,
    TunnelTabFrame,
    build_tunnel_menu_items,
    format_interval,
    format_tunnel_summary,
    menu_signature_part,
    merge_discovered_targets,
    run_discover_hosts_dialog,
)

__all__ = [
    "STRINGS",
    "TunnelTabFrame",
    "build_tunnel_menu_items",
    "format_interval",
    "format_tunnel_summary",
    "menu_signature_part",
    "merge_discovered_targets",
    "run_discover_hosts_dialog",
]
