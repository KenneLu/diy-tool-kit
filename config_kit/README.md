# config_kit —— 线程安全的原子 JSON 配置读写

## 定位

纯标准库公共组件，统一封装桌面工具 JSON 配置文件的安全读写，消除并发写截断、UTF-8 BOM 污染、保存配置时丢失其他模块字段（如 `language`）以及误将明文凭据写入出厂配置的风险。

## 对外接口

| 函数 | 说明 |
|---|---|
| `load_json_config(path, defaults=None, *, strip_keys=None, forbidden_keys=None, on_error=None)` | 线程安全读取 JSON（`utf-8-sig` 容忍 BOM）；文件缺失或损坏时回退 `defaults` 深拷贝，不阻断启动 |
| `save_json_config(path, data, *, merge_existing=True, preserve_keys=None, strip_keys=None, forbidden_keys=None, indent=2, ensure_ascii=False)` | 按路径加 `RLock`，先写同目录临时文件并 `fsync`，再通过 `os.replace` 原子替换目标文件（强制无 BOM UTF-8） |

## 键保护与凭据防呆

- **`merge_existing=True`（默认）**：写入前在锁内重读磁盘现有对象作为基底再覆盖新值，自动保留由 `i18n` 等独立模块维护的键（例如 `"language"`）；
- **`preserve_keys`**：当显式关闭 `merge_existing=False` 时，仅保活磁盘中指定名称且未在本次 `data` 提供的顶层键；
- **`strip_keys`**：支持普通键名（匹配任意层级）或点号嵌套路径（如 `"llm.api_key"`），读写时自动剥离不落盘的字段；
- **`forbidden_keys`**：存在非空禁止键时立即抛出 `ValueError` 并中止写入，防止明文 `api_key` 或令牌进入发布配置。

## 接入示例

```python
from template.config_kit import load_json_config, save_json_config
from template.paths import CONFIG_PATH

DEFAULTS = {"host": "127.0.0.1", "port": 3080}
cfg = load_json_config(CONFIG_PATH, defaults=DEFAULTS)

# 保存时自动保留磁盘中的 language 等未知键，同时阻止明文 api_key 写入
save_json_config(CONFIG_PATH, cfg, merge_existing=True, forbidden_keys=("api_key",))
```
