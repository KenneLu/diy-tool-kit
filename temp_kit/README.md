# temp_kit —— 软件临时目录标准件（每工具独立 / 四层清理 / 崩溃日志）

> 蓝本：pytest 的 `pytest-of-<用户>\pytest-<编号>\`、Go 的 `t.TempDir()`、Jest 的 `os.tmpdir()`；崩溃日志对齐 Windows WER `CrashDumps\` 与 Electron `Crashpad\`。

## 定位

纯函数库：不依赖具体工具，从参数卡 `APP_ID` 自动取工具名，工具零配置继承。管两件事：

1. **软件临时目录**（测试临时文件 + 运行时散文件）：放 `%TEMP%\<APP_ID>\<场景>-<时间戳>-<随机>\`；
2. **崩溃日志**：放 `<LOG_DIR>\crash\<场景>-<时间戳>-<随机>.log`，一件一文件，保留最近 10 份。

**不含**：普通日志（`log_kit`）、更新暂存的清扫（`update_helper.sweep_stale_update_dirs`）。

## 路径

| 用途 | 路径 |
|---|---|
| 临时根 | `%TEMP%\<APP_ID>\` |
| 临时子目录 | `%TEMP%\<APP_ID>\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>\` |
| 崩溃日志 | `<LOG_DIR>\crash\<场景>-<YYYYMMDD-HHMMSS>-<6位随机>.log` |

**工具名即目录名**（归属清晰）；崩溃日志**不放临时目录**——临时目录会被清理，证据放进去会丢。

## 对外接口（稳定承诺）

| 名称 | 说明 |
|---|---|
| `temp_root()` | 本工具临时根 `%TEMP%\<APP_ID>\` |
| `scratch_dir(scene="scratch") -> Path` | 建临时子目录并登记，返回路径 |
| `rmtree_cleanup(path, tries=10, delay=0.2) -> bool` | 删目录并**回读确认**；返回 True 仅当确认不存在 |
| `sweep(max_age=24*3600, keep=3, log=None) -> int` | 保留最近 `keep` 个 + 清超过 `max_age` 的；返回清理数 |
| `crash_log_dir(base=None) -> Path` | 崩溃日志目录 `<base>\crash\`（base 默认 LOG_DIR） |
| `write_crash_log(scene, text, directory=None) -> Path \| None` | 写一条崩溃日志（一件一文件），保留 10 份轮转 |
| （`atexit` 自动注册） | 退出钩子：异常退出时兜住本进程登记的目录 |

## 四层清理

| 层 | 做什么 | 谁负责 |
|---|---|---|
| 退出删 | 进程正常退出时显式删掉自己建的目录 | `rmtree_cleanup()` |
| 退出钩子 | 异常退出（未捕获异常 / `sys.exit`）时尝试删 | `atexit`（自动注册） |
| 保留 N=3 | 最多保留最近 3 个目录，超出的删 | `sweep()` |
| 年龄上限 24h | 超过 24 小时的目录强制删 | `sweep()` |

**调用点**：产品启动时 `sweep()`；跑测试前 `sweep()`；测试结束对自建目录 `rmtree_cleanup()`。

## 边界

- **只清本工具自己的目录**：`sweep()` 只处理 `%TEMP%\<APP_ID>\` 下**符合标准命名**的条目；
  `%TEMP%` 根下其他内容不动。
- **update 暂存例外**：`<APP_ID>-update-*` 不符合标准命名，`sweep()` 原样跳过，交给
  `update_helper.sweep_stale_update_dirs` 按 >1h 规则处理（它可能跨很长时间，按普通规则删会
  破坏正在进行的更新）。
- **并发**：年龄上限保证不碰活跃目录（正在跑的目录远小于 24h）。
- **证据日志**：`sweep(..., log=...)` 传工具自己的日志回调；无回调走标准日志。

## 参数

保留 N=3；年龄上限 24h；崩溃日志保留 10 份（对齐 Windows WER 的 `DumpCount=10`）。
