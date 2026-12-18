# i18n —— 轻量中英双语模块

## 定位

数据驱动的轻量多语言方案：代码只管语言探测、加载、回退与格式化，词条存放在工具根目录 `locales/zh.json` 与 `locales/en.json`（UTF-8 扁平键值表）。
查询顺序为「当前语言词表 → 中文基准词表 `TABLES["zh"]` → 内置兜底词表 → 原始 key」，缺失键值不会抛出异常。

## 对外接口

| 函数 | 说明 |
|---|---|
| `init(language="auto")` | 初始化当前语言（`"zh"` / `"en"` / `"auto"`，`"auto"` 跟随 Windows UI 语言） |
| `current_lang()` | 读取当前语言（推荐访问器，切语言后立即反映最新值） |
| `t(key, *args, **kwargs)` | 按当前语言取词，支持 `%` 与 `{name}` 格式化 |
| `load_tables(locales_dir)` | 从指定目录合并 `zh.json` 与 `en.json` |
| `load_language_from_config(cfg)` / `save_language_to_config(cfg, lang)` | 从配置文件读写 `language` 字段 |
| `detect_system_lang()` / `available_langs()` | 检测系统语言 / 列出已加载语言列表 |

包门面仅按引用绑定函数并通过 PEP 562 `__getattr__` 委派子模块状态，外部请始终优先通过 `current_lang()` 读取当前语言。

## 接入步骤

1. 在工具根目录建立 `locales/zh.json` 与 `locales/en.json`，并在 PyInstaller 中用 `--add-data` 随包分发；
2. 启动早期调用 `i18n.init(i18n.load_language_from_config(CONFIG_PATH))`；
3. 菜单语言切换项固定显示 `English / 中文`（两表同值），切换后保存配置并显式触发菜单重建；
4. 构建与 CI 校验中英键集齐平、无空译文以及中文词表排版规范。

## 中英文混排空格规范

中文与拉丁字母或英文单词之间保留一个半角空格（如 `启动 ReMe`、`SSH 隧道`），英文词表按英文自然习惯书写：

- URL、命令、代码、路径与格式占位符（`%s` / `{name}`）保持原样；
- 数字与中文单位间保持同一工具内风格一致；
- 自动校验正则：`[\u4e00-\u9fff][A-Za-z]|[A-Za-z][\u4e00-\u9fff]`（剔除 URL、反引号代码段与占位符后零命中）。
