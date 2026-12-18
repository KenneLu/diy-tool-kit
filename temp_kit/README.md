# temp_kit —— 软件临时目录与崩溃日志组件

## 定位

纯标准库公共组件，自动从参数卡 `APP_ID` 读取工具标识，负责两类文件生命周期：

1. **软件临时目录**（测试临时目录与运行时散文件）：`%TEMP%\<APP_ID>\<场景>-<时间戳>-<随机>\`（可通过 `<APP_ID 派生>_SCRATCH_DIR` 覆盖父目录）；
2. **崩溃日志**：首选 `<LOG_DIR>\crash\<场景>-<时间戳>-<随机>.log`，一件一文件、保留最近 10 份；首选目录不可写时兜底到 `%TEMP%\<APP_ID>\crash\` 并打印警告。

普通运行日志归 `log_kit`，更新暂存清扫归 `update_helper.sweep_stale_update_dirs`。

## 路径约定

| 用途 | 路径 |
|---|---|
| 临时根目录 | `%TEMP%\<APP_ID>\`（或 `%<APP_ID 派生>_SCRATCH_DIR%\<APP_ID>\`） |
| 临时子目录 | `%TEMP%\<APP_ID>\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>\` |
| 崩溃日志（首选） | `<LOG_DIR>\crash\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>.log` |
| 崩溃日志（不可写兜底） | `%TEMP%\<APP_ID>\crash\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>.log` |

崩溃日志兜底目录 `crash` 显式排除在 `sweep()` 清理与泄漏校验之外，确保异常证据不被误删。

## 对外接口

| 名称 | 说明 |
|---|---|
| `temp_root() -> Path` | 本工具临时根目录（支持 `<APP_ID 派生>_SCRATCH_DIR` 重定向） |
| `scratch_dir(scene="scratch") -> Path` | 创建标准命名临时子目录并登记退出兜底 |
| `clear_readonly(path)` | 递归清除只读文件属性，避免 Windows 删除只读文件报错 |
| `rmtree_cleanup(path, tries=10, delay=0.2) -> bool` | 清只读、释放落在待删目录内的文件日志句柄、删除并回读确认 |
| `sweep(max_age=24*3600, keep=3, log=None) -> int` | 清理超龄或超出最近 `keep` 份的标准命名目录（跳过 `crash` 与已打标记的更新暂存）；清理前释放对应目录内的文件日志句柄且不触碰外部主日志器 |
| `crash_log_dir(base=None) -> Path` | 返回 `<base>\crash\`（`base` 默认 `LOG_DIR`） |
| `write_crash_log(scene, text, directory=None, warn=None) -> Path \| None` | 写入单件崩溃日志并按 10 份轮转；首选不可写时兜底到 `%TEMP%\<APP_ID>\crash\` 并触发 `warn` |
| `mark_staging(path)` / `is_managed_staging(path)` | 为更新暂存目录写入或识别 `.temp-kit-staging` 标记 |
| `gate_entries(warn=None)` / `gate_save(path=None)` / `gate_check(path=None)` | 基于 `temp_root()` 记录并比对测试前后新增临时条目 |
| `legacy_entries()` | 列出 `%TEMP%` 根目录下的 `<APP_ID>-*` 历史形态条目，仅用于警告观察 |

## 四层清理机制

| 层级 | 作用 | 触发方式 |
|---|---|---|
| 退出删 | 正常退出时显式删除自建目录并回读确认 | `rmtree_cleanup()` |
| 退出钩子 | 异常退出或 `sys.exit` 时尝试回收本进程登记目录 | `atexit` 自动注册 |
| 保留上限 | 最多保留最近 3 个标准命名目录 | 启动期 `sweep()` |
| 年龄上限 | 清理超过 24 小时的标准命名目录 | 启动期 `sweep()` |

## 边界与注意事项

- **句柄释放范围精确受限**：清理时只关闭 `baseFilename` 落在待删目录之内的文件日志处理器，不调用全局 `logging.shutdown()`，不会中断主应用写往 `%LOCALAPPDATA%` 的运行日志；
- **更新暂存豁免以标记文件为准**：仅含 `.temp-kit-staging` 标记文件的目录被豁免，避免名称前缀被仿冒；
- **只清理本工具目录**：`sweep()` 与泄漏校验只作用于 `temp_root()` 内，不触碰系统 `%TEMP%` 根目录的其他内容。
