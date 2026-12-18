# autostart —— 开机自启三件套

## 定位

管理 Windows 用户级开机自启（`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，免管理员权限）。
注册表键名读取参数卡 `AUTOSTART_KEY`（默认跟随 `APP_NAME`）；目标路径策略按「显式 `target` 参数 → `appconfig.AUTOSTART_TARGET` → `"stable"`」解析。

## 对外接口

| 函数 | 说明 |
|---|---|
| `get_autostart_cmd(target=None)` | 构造启动命令行；`"stable"` 优先返回 `INSTALL_EXE`（不存在时回退当前 exe），`"runtime"` 始终返回当前运行中的 exe；源码开发态返回 `pythonw` + 脚本路径 |
| `is_autostart_enabled()` | 查询 `Run\<AUTOSTART_KEY>` 是否存在 |
| `set_autostart(enabled, target=None)` | 写入或删除 `Run\<AUTOSTART_KEY>`，透传 `target` 给 `get_autostart_cmd()` |
| `migrate_autostart(log=print, target=None)` | 打包态启动自愈：已有注册值与当前目标命令行不一致或目标失效时自动重写；条目不存在时不新建；非冻结开发态不触碰注册表 |

## 接入步骤

1. 在工具参数卡 `src/app_params.py` 按需设置 `AUTOSTART_KEY` 与 `AUTOSTART_TARGET`（就地更新工具设为 `"runtime"`）；
2. 在 `main()` 启动早期调用 `migrate_autostart(log=log)`；
3. 托盘菜单添加「开机自启」勾选框，状态绑定 `is_autostart_enabled()`，点击调用 `set_autostart(...)`。

## 边界与注意事项

- `AUTOSTART_KEY` 决定注册表值名称，已发布工具改名会导致存量自启项断链；
- 可执行文件名不携带版本号，确保就地升级后自启路径持续有效；
- 命令行存活判定会逐一校验全部带引号路径片段，覆盖源码态「解释器在但入口脚本丢失」的失效情形；
- `migrate_autostart` 遇到条目不存在与读取失败会分别写日志，不会替用户静默重新打开自启。
