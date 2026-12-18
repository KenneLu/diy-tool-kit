# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: update_ui | TEMPLATE-VER: 1.2.0
"""update_ui 包门面：统一更新交互的 Tk 实现（与 update_helper 的下载与暂存解耦）。"""
from .update_ui import CHECK_STRINGS, STRINGS, format_progress, run_check_flow, run_download_dialog

__all__ = ["CHECK_STRINGS", "STRINGS", "format_progress", "run_check_flow", "run_download_dialog"]
