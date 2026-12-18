# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: i18n | TEMPLATE-VER: 2.3.1
"""i18n｜数据驱动的轻量中英双语模块。

代码只负责语言探测、词表加载、缺失回退与格式化；词条存放在工具根目录的
`locales/zh.json` 与 `locales/en.json`（扁平键值表，UTF-8）。
查询回退顺序：当前语言表 → 中文基准表 `TABLES["zh"]` → 内置兜底表 `_BUILTIN_ZH` → 原始 key，
保证任何缺失都不抛出 KeyError。

语言状态保存在 `_STATE` 字典，推荐通过 `current_lang()` 读取；`LANG` 仅作为只读派生兼容属性。
"""
import json
import os
import sys
from pathlib import Path

_BUILTIN_ZH = {"menu_quit": "退出", "menu_open_logs": "打开日志目录"}
_BUILTIN_EN = {"menu_quit": "Quit", "menu_open_logs": "Open log folder"}

TABLES = {"zh": dict(_BUILTIN_ZH), "en": dict(_BUILTIN_EN)}

# 「对外可见状态」的唯一写入点（§状态唯一写入点）。2.2.0 起 `LANG` **不再是可被 global
# 重绑的模块级标量**，而是由本模块的 `__getattr__` 现算的只读派生值——于是
# `from .i18n import *` **拿不到它**（`import *` 不搬运派生名），旧缺陷在结构上无法复现：
# 那个缺陷正是"模块级标量 + 函数内 global + 包 import * 读死副本"，害过一次（菜单不刷新）。
_STATE = {"lang": "zh"}

def __getattr__(name):
    """PEP 562：`LANG` 由 `_STATE` 派生（读得到、永远活值、模块里没有该全局）。"""
    if name == "LANG":
        return _STATE["lang"]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
# 门禁 2（§构建门禁）断言的核心键集：词表必须能回答这些键
KEY_MIN_SET = ("menu_quit", "menu_open_logs")

def load_tables(locales_dir):
    """从 locales_dir 合并 zh.json / en.json（数据文件，随工具分发）。失败静默。"""
    for lang, filename in (("zh", "zh.json"), ("en", "en.json")):
        path = os.path.join(str(locales_dir), filename)
        try:
            with open(path, encoding="utf-8") as f:
                TABLES[lang].update(json.load(f))
        except (OSError, ValueError):
            pass

def detect_system_lang():
    try:
        import ctypes
        return "zh" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0xFF == 0x04 else "en"
    except Exception:
        return "zh"

def init(language="auto"):
    if language == "auto":
        language = detect_system_lang()
    _STATE["lang"] = language if language in TABLES else "zh"

def current_lang():
    """当前语言（**推荐给消费者的唯一读法**；2.1.1 新增）。

    状态经访问器暴露，不作为可变全局被外部读取——这样包门面无论怎么导入，
    读到的都是子模块真值，而不是 `from .i18n import *` 拷出的死副本。
    """
    return _STATE["lang"]

def t(key, *args, **kwargs):
    """取词并支持 `%` 与 `{name}` 两种格式化。

    回退顺序：当前语言词表 → 中文基准词表 `TABLES["zh"]` → 内置兜底表 `_BUILTIN_ZH` → 原始 key。
    """
    text = (
        TABLES.get(_STATE["lang"], {}).get(key)
        or TABLES.get("zh", {}).get(key)
        or _BUILTIN_ZH.get(key)
        or key
    )
    if args and "%" in text:
        text = text % args
    if kwargs:
        text = text.format(**kwargs)
    return text

def available_langs():
    return sorted(TABLES.keys())

def load_language_from_config(config_path):
    try:
        with open(config_path, encoding="utf-8-sig") as f:
            return str(json.load(f).get("language", "auto"))
    except Exception:
        return "auto"

def save_language_to_config(config_path, language):
    try:
        cfg = {}
        if os.path.exists(config_path):
            with open(config_path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        cfg["language"] = language
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def _locales_dir():
    """locales 数据目录：从本文件位置逐级向上查找（平铺与 src/modules 布局都命中）；
    打包态回退 _MEIPASS（PyInstaller --add-data 落点）。找不到时退回最后一级
    （load_tables 对缺失文件静默，兜底表保证机制可用）。"""
    here = Path(__file__).resolve().parent
    for base in (here, *here.parents):
        cand = base / "locales"
        if cand.is_dir():
            return cand
    meipass = getattr(sys, "_MEIPASS", "")
    return Path(meipass) / "locales" if meipass else here / "locales"

load_tables(_locales_dir())
