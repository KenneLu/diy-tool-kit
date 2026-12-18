# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: config_kit | TEMPLATE-VER: 1.0.0
"""config_kit 包门面：线程安全的原子 JSON 配置读写。"""
from .config_kit import load_json_config, save_json_config

__all__ = ["load_json_config", "save_json_config"]
