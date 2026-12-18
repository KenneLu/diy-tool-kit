# log_kit —— 滚动运行日志组件

## 定位

提供统一的运行日志写入口与「打开日志目录」能力。日志位于用户数据区 `%LOCALAPPDATA%\<APP_ID>\logs\`，默认单文件 1 MB、保留 3 份滚存（总量约 4 MB 封顶）。

## 对外接口

| 名称 | 说明 |
|---|---|
| `make_logger(log_dir)` | 返回 `(log, open_log_dir)` 两个闭包；`log(*parts)` 为可变参数 print 形态（空格拼接），`open_log_dir()` 打开日志目录 |
| `get_logger(log_dir)` | 初始化或返回命名 `Logger`（`RotatingFileHandler`，UTF-8），自动接收 `str` 或 `Path` |
| `last_init_error()` / `LAST_INIT_ERROR` | 实时读取最近一次初始化失败原因（空串表示正常） |
| `LOG_MAX_BYTES` / `LOG_BACKUPS` | 滚动参数常量（1 MB / 3 份备份） |

## 接入步骤

1. 初始化：`log, open_log_dir = log_kit.make_logger(LOG_DIR)`；
2. 托盘菜单添加「打开日志目录」项绑定 `open_log_dir`；
3. 将可变参 `log` 透传给 `update_helper`、`tray_kit`、`autostart`、`temp_kit` 等组件。

## 边界与注意事项

- **初始化 fail-safe**：目录不可创建或日志文件被占用时自动退化为 `logging.NullHandler`，原因记入 `LAST_INIT_ERROR`，绝不外抛异常阻断启动；`open_log_dir()` 同样吞异常；
- **普通日志与崩溃日志分离**：崩溃日志通过 `temp_kit.write_crash_log()` 写入 `logs\crash\`，不混入普通滚动日志；
- **脱敏要求**：严禁向日志写入 API Key、令牌或用户敏感数据。
