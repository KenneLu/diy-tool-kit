# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: config_kit | TEMPLATE-VER: 1.0.0
"""config_kit｜线程安全的原子 JSON 配置读写公共组件。

提供面向桌面工具配置落盘的统一原语：
  * 读：`utf-8-sig` 容忍 BOM，文件缺失或损坏时回退 `defaults` 深拷贝，不阻断启动；
  * 写：强制无 BOM `utf-8` 写入同目录临时文件并 `fsync`，随后通过 `os.replace` 原子替换；
  * 并发：按规范化绝对路径维护独立 `threading.RLock`，避免多线程交错读写截断配置；
  * 键保护：支持 `merge_existing` / `preserve_keys` 保活其他模块写入的未知键（如 `"language"`），
    支持 `strip_keys` 落盘剥离与 `forbidden_keys` 阻断明文凭据（如 `api_key`）写入磁盘。
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

_LOCK_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


def _path_lock(path: Path) -> threading.RLock:
    """为每个规范化配置文件路径返回唯一 `RLock`。"""
    key = os.path.normcase(os.path.abspath(str(path)))
    with _LOCK_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _is_non_empty_secret(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, set, tuple)):
        return bool(value)
    return True


def _strip_key_rule(obj: Any, rule: str) -> None:
    """按单个键名或点号路径就地移除目标键。"""
    if not isinstance(obj, dict) or not rule:
        return
    if "." in rule:
        parts = rule.split(".")
        cur: Any = obj
        for part in parts[:-1]:
            if not isinstance(cur, dict) or part not in cur:
                return
            cur = cur[part]
        if isinstance(cur, dict):
            cur.pop(parts[-1], None)
        return
    obj.pop(rule, None)
    for val in list(obj.values()):
        if isinstance(val, dict):
            _strip_key_rule(val, rule)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    _strip_key_rule(item, rule)


def _find_forbidden_hits(obj: Any, rule: str, prefix: str = "") -> list[str]:
    """查找满足禁止规则且值非空的字段路径列表。"""
    hits: list[str] = []
    if not isinstance(obj, dict) or not rule:
        return hits
    if "." in rule:
        parts = rule.split(".")
        cur: Any = obj
        for part in parts:
            if not isinstance(cur, dict) or part not in cur:
                return hits
            cur = cur[part]
        if _is_non_empty_secret(cur):
            hits.append(rule)
        return hits
    for k, v in obj.items():
        cur_path = f"{prefix}.{k}" if prefix else str(k)
        if k == rule and _is_non_empty_secret(v):
            hits.append(cur_path)
        if isinstance(v, dict):
            hits.extend(_find_forbidden_hits(v, rule, cur_path))
        elif isinstance(v, list):
            for idx, item in enumerate(v):
                if isinstance(item, dict):
                    hits.extend(_find_forbidden_hits(item, rule, f"{cur_path}[{idx}]"))
    return hits


def _apply_strip(data: dict[str, Any], strip_keys: Iterable[str] | None) -> None:
    if not strip_keys:
        return
    for rule in strip_keys:
        _strip_key_rule(data, str(rule))


def _check_forbidden(data: dict[str, Any], forbidden_keys: Iterable[str] | None) -> None:
    if not forbidden_keys:
        return
    all_hits: list[str] = []
    for rule in forbidden_keys:
        all_hits.extend(_find_forbidden_hits(data, str(rule)))
    if all_hits:
        joined = ", ".join(sorted(set(all_hits)))
        raise ValueError(f"refusing to process non-empty forbidden config key(s): {joined}")


def _read_raw_dict(target: Path, on_error: Callable[[Exception], Any] | None = None) -> dict[str, Any] | None:
    if not target.is_file():
        return None
    try:
        raw = target.read_text(encoding="utf-8-sig")
        if not raw.strip():
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError(f"JSON root must be an object, got {type(parsed).__name__}")
        return parsed
    except Exception as exc:  # noqa: BLE001
        if on_error is not None:
            try:
                on_error(exc)
            except Exception:
                pass
        return None


def load_json_config(
    path: str | os.PathLike[str],
    defaults: dict[str, Any] | None = None,
    *,
    strip_keys: Iterable[str] | None = None,
    forbidden_keys: Iterable[str] | None = None,
    on_error: Callable[[Exception], Any] | None = None,
) -> dict[str, Any]:
    """线程安全读取 JSON 配置（`utf-8-sig` 容忍 BOM）。

    文件不存在、为空或 JSON 损坏时返回 `defaults` 深拷贝（不抛出异常）。
    当传入 `strip_keys` 时，返回结果会剥离对应键；传入 `forbidden_keys` 时，
    若配置中存在非空禁止键则抛出 `ValueError`。
    """
    target = Path(path)
    base: dict[str, Any] = copy.deepcopy(defaults) if isinstance(defaults, dict) else {}
    with _path_lock(target):
        disk = _read_raw_dict(target, on_error=on_error)
    if disk is not None:
        base.update(disk)
    _apply_strip(base, strip_keys)
    _check_forbidden(base, forbidden_keys)
    return base


def save_json_config(
    path: str | os.PathLike[str],
    data: dict[str, Any],
    *,
    merge_existing: bool = True,
    preserve_keys: Iterable[str] | None = None,
    strip_keys: Iterable[str] | None = None,
    forbidden_keys: Iterable[str] | None = None,
    indent: int = 2,
    ensure_ascii: bool = False,
) -> Path:
    """线程安全原子写入 JSON 配置（无 BOM UTF-8 + 同目录临时文件 `os.replace`）。

    参数说明：
    - `merge_existing=True`：锁内重读磁盘现存对象作为基底再覆盖 `data`，自动保活未知键；
    - `preserve_keys`：在 `merge_existing=False` 时，仅保活磁盘中指定名称且未在 `data` 提供的顶层键；
    - `strip_keys`：落盘前剥离不应保存的键（支持顶层/任意层级键名或点号嵌套路径）；
    - `forbidden_keys`：落盘前拦截非空敏感键（如明文 `api_key`），命中直接抛出 `ValueError` 不写盘。
    """
    if not isinstance(data, dict):
        raise TypeError(f"config data must be a dict, got {type(data).__name__}")
    target = Path(path)
    payload = copy.deepcopy(data)
    _apply_strip(payload, strip_keys)
    _check_forbidden(payload, forbidden_keys)

    with _path_lock(target):
        disk = _read_raw_dict(target)
        if merge_existing and disk is not None:
            merged = copy.deepcopy(disk)
            merged.update(payload)
            final_data = merged
        elif not merge_existing and preserve_keys and disk is not None:
            final_data = copy.deepcopy(payload)
            for key in preserve_keys:
                if key not in final_data and key in disk:
                    final_data[key] = copy.deepcopy(disk[key])
        else:
            final_data = payload

        _apply_strip(final_data, strip_keys)
        _check_forbidden(final_data, forbidden_keys)

        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(final_data, ensure_ascii=ensure_ascii, indent=indent) + "\n"
        tmp = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(serialized)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(str(tmp), str(target))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    return target
