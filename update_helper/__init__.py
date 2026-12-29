# TEMPLATE-MODULE: update_helper | TEMPLATE-VER: 1.8.0
"""update_helper 包门面：只按引用绑定函数，动态状态通过 PEP 562 `__getattr__` 委派子模块真值。

推荐使用 `update_ready()` / `pending_cmd()` 读取状态，退出收尾使用 `launch_pending_cmd()`。
"""
from . import update_helper
from .update_helper import (
    build_apply_script,
    check_update,
    classify_http_error,
    download_and_prepare,
    failed_marker_path,
    http_error_hint,
    is_frozen_install,
    launch_pending_cmd,
    pending_cmd,
    pop_failed_update_note,
    reset_check_cache,
    resolve_staged_dir,
    resolve_update_base_url,
    sweep_stale_update_dirs,
    update_base_url_env_name,
    update_ready,
    verify_zip_sha256,
)

__all__ = [
    "update_helper", "build_apply_script", "check_update", "classify_http_error",
    "download_and_prepare", "failed_marker_path", "http_error_hint", "is_frozen_install",
    "launch_pending_cmd", "pending_cmd", "pop_failed_update_note", "reset_check_cache",
    "resolve_staged_dir", "resolve_update_base_url", "sweep_stale_update_dirs",
    "update_base_url_env_name", "update_ready", "verify_zip_sha256",
]

def __getattr__(name):
    """PEP 562：包命名空间查不到的名字（`UPDATE_READY`/`PENDING_CMD`/…）每次读取取真值。"""
    try:
        return getattr(update_helper, name)
    except AttributeError:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}") from None
