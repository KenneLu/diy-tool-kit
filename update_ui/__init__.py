# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: update_ui | TEMPLATE-VER: 1.3.0
"""update_ui 包门面：统一更新交互的 Tk 实现（与 update_helper 的下载与暂存解耦）。"""
from .update_ui import (
    CHECK_STRINGS,
    STRINGS,
    dialogs_suppressed,
    format_progress,
    run_check_flow,
    run_download_dialog,
    user_notification_quiet,
)

__all__ = [
    "CHECK_STRINGS",
    "STRINGS",
    "dialogs_suppressed",
    "format_progress",
    "run_check_flow",
    "run_download_dialog",
    "user_notification_quiet",
]
