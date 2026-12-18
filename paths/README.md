# paths —— 数据区 / 播种 / 稳定安装位

> 蓝本：local-speak2text/paths.py（reme-helper 同款四区设计）。

## 定位

所有路径的唯一出处：`APP_DIR`（程序本体）、`RUN_DIR`（本次运行的包）、
`USER_DATA_DIR`(用户数据)、`INSTALL_DIR`（稳定安装位）。config / log / update
全部派生自这里，**任何模块禁止自己拼路径**。

## 对外接口（稳定承诺）

| 名称 | 说明 |
|---|---|
| `APP_DIR` / `RUN_DIR` | 打包后 = exe 所在目录；开发态 = 仓库根 |
| `USER_DATA_DIR` | `%LOCALAPPDATA%\<APP_ID>\`；**整体可被 `<APP_ID 大写>_DATA_DIR` env 重定向**（测试/工具链实例必须重定向，严禁与常驻实例共享任何落盘文件） |
| `CONFIG_PATH` | 默认 `USER_DATA_DIR/config.json`；可通过 `<APP_ID 派生式>_CONFIG` 显式指定（首尾空白自动忽略）。派生式 = `APP_ID.upper().replace('-','_') + '_CONFIG'` |
| `LEGACY_CONFIG_PATH` | exe 同级出厂种子配置，仅 `seed_config()` 首次播种时读取一次 |
| `LOG_DIR` / `LOG_PATH` | `USER_DATA_DIR/logs/`，由 `log_kit` 消费 |
| `UPDATE_DIR` | `update_helper` 的下载与暂存目录 |
| `INSTALL_DIR` / `INSTALL_EXE` | 稳定安装位：`%LOCALAPPDATA%\<APP_ID>\app\` |
| `is_stable_install()` | 当前 exe 是否位于稳定安装位 |
| `ensure_user_dirs()` / `seed_config()` | 创建用户数据目录并将出厂种子配置一次性播种到用户数据区 |
| `migrate_log_dir(log=None)` | 将旧 `log/` 中的历史日志迁入 `logs/`（`seed_config()` 自动调用）：保留原文件名与时间戳；目标重名时按 `<name>.pre-logs<suffix>`、`<name>.pre-logs-2<suffix>` 依次编号避免覆盖或永久跳过；被占用文件留待下次；旧目录搬空后自动删除 |
| `hold_exe_delete_guard()` / `hold_no_delete(p)` | 活实例对自身 exe 持有不含 `FILE_SHARE_DELETE` 的内核句柄，防止运行中目录被删除或改名。在 `main()` 早期（托盘或窗口创建之前）调用一次并持有至进程结束；获取失败只记日志放行；非冻结开发态自动跳过 |

## 采纳步骤

1. 本模块经工具仓 `src/template` 借条自动落地；确认 `appconfig` 在位（唯一 import）；
2. `main()` 最先调用 `seed_config()`，之后所有模块从这里拿路径；
3. 测试/CI 里设 `<APP>_DATA_DIR` 指向临时目录（实例隔离）；
   需要连配置文件位置也钉死时再设 `<APP>_CONFIG`（1.1.3+）；
4. **`main()` 在托盘/窗口创建之前调用 `hold_exe_delete_guard(log=log)`**（exe-delete-guard，1.1.4+）——
   顺序不能再往后挪，晚一步就等于那一步的窗口期没有保护。

## 边界与注意事项

- exe 同级文件在运行时被锁定、更新时整目录替换——除出厂种子外禁止向 `APP_DIR` 写入运行态数据或状态文件；
- 大型资源（如语音模型）放在安装目录外或 exe 同级子目录不入库，配置存相对路径时配套向上查找回退；
- 独立服务的运行状态与业务账本应以权威产物或接口为准，避免单靠日志推断。
