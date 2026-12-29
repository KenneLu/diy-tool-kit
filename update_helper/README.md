# update_helper —— 在线更新三段式（查 → 下 → 换）

## 定位

提供完整的三段式在线更新机制：

1. **查**：查询 GitHub Releases 最新版本（进程内 24 小时节流 + `ETag` 304 免扣配额 + 公开 `releases/latest` 网页 302 跳转兜底），精细区分 `403`/`429` 限频（解析 `X-RateLimit-Reset`/`Retry-After` 换算本地重试时刻并冷却短路）、`401` 鉴权、`403` 拒绝与 `404` 缺失，支持脱敏主日志；
2. **下**：下载发布压缩包与 `.sha256` 校验文件（缺失或不匹配即中止）、进程内防重入锁、清空解包目录并做 Zip Slip 越界校验、按内容解析唯一包根；支持严格 Fail-Closed 纯数字回环本地测试源（仅 `http://127.0.0.1:<port>` 与 `http://[::1]:<port>`，拒绝 `localhost`/外网/跨主机重定向并强制绕过系统代理）；
3. **换**：生成一次性替换脚本（等待旧进程退出 → 静置释放映像 → 快照校验 → `robocopy /e /purge` 覆盖 → 失败自动从快照回滚并写入 `update.failed` 标记 → 拉起新版本 → 清理暂存与脚本自删）。

## 包根解析与发布布局

`download_and_prepare()` 先清空并解压到 `<update_dir>/package/`，随后通过 `resolve_staged_dir()` 按内容解析包根（与目录名和版本号无关）：

| 发布 zip 布局 | 说明 |
|---|---|
| 嵌套稳定目录 `<APP_ID>/` | 推荐布局，内层目录名稳定且不带版本号 |
| 扁平 zip | 可执行文件直接位于压缩包根目录 |

找到 0 个或多个含目标可执行文件的候选目录时，均立即抛出 `RuntimeError` 中止。

版本号写入可执行文件的 PE 文件属性（`build_release/version_file.py`）与发布资产文件名（`<APP_ID>-<版本>-windows-x64.zip`），不出现在安装目录、可执行文件名或 zip 内层目录名中。

## 对外接口

| 符号 | 说明 |
|---|---|
| `is_frozen_install()` | 返回当前是否以打包冻结态运行 |
| `check_update(current_version, force=False, repo=None, lang=None, *, log=None, base_url=None, allow_web_fallback=True)` | 节流检查最新版本（支持 `ETag`、公开网页跳转兜底、限频冷却短路与本地数字回环源），返回兼容四键并增量提供 `error_kind` / `http_status` / `retry_after_s` / `reset_at` / `from_cooldown` |
| `download_and_prepare(latest, target_dir, update_dir, log=…, backup_dir=None, snapshot_dir=None, repo=None, exe_name=None, progress=None, require_frozen=False, lang=None, preserve_dirs=None, *, base_url=None)` | 校验下载、安全解压并生成替换脚本；带进程内防重入锁、打包态可选守卫、`.temp-kit-staging` 标记、可选保留目录白名单与严格 Fail-Closed 回环测试源 |
| `resolve_update_base_url(base_url=None)` / `update_base_url_env_name()` | 校验并规整本地纯数字回环测试源（仅 `127.0.0.1` / `[::1]`，拒绝非回环与 `localhost`） |
| `classify_http_error(exc, now=None)` / `reset_check_cache()` | 结构化 HTTP 错误分类（兼容无 `headers` 单测桩）与进程内检查缓存/冷却重置 |
| `resolve_staged_dir(update_dir, exe_name=None)` | 按内容解析解压包根的纯函数 |
| `update_ready()` / `pending_cmd()` | 读取最新可用版本号或待执行替换脚本路径的访问器 |
| `launch_pending_cmd(cmd=None, log=…)` | 以全路径 `%SystemRoot%\System32\cmd.exe` 和 `CREATE_NO_WINDOW` 无窗口拉起替换脚本 |
| `pop_failed_update_note(update_dir, log=…, lang=None)` | 先读取并记录上次失败 `update.failed` 标记、再删除标记，返回对应语言提示 |
| `sweep_stale_update_dirs(max_age=3600.0, extra_dirs=None)` | 清扫 `%TEMP%` 与可选 `extra_dirs` 中超过 `max_age` 秒的过期更新暂存与脚本 |
| `verify_zip_sha256(zip_path, sha_text, lang=None)` | 纯函数完整性校验；缺失校验值或不匹配均返回失败 |
| `http_error_hint(exc, lang=None)` / `failed_marker_path(update_dir)` / `build_apply_script(…)` | 配额说明、失败标记路径与替换脚本纯函数渲染器 |

## 替换脚本安全约束

1. **全路径外部命令与无管道等待**：`tasklist` 写文件配合 `find` 读取，规避无控制台管道阻塞与外部 `PATH` 覆盖；
2. **等待节拍与静置**：使用全路径 PowerShell `Start-Sleep`（不受 loopback ICMP 丢包影响），退出后静置 `UPDATE_SETTLE_MS` 并使用 `/R:5 /W:1` 快速重试；
3. **快照失败中止**：对当前安装目录做快照后立即校验 `robocopy` 返回码，返回 `>= 8` 时中止更新并保留现场，绝不在无回退快照的情况下执行 `/purge`；
4. **失败自动回滚与启动前存在性确认**：覆盖失败时从快照回铺；每一条 `start` 路径前均校验目标可执行文件存在，防止弹出无法关闭的模态错误框；
5. **非 ANSI 路径安全落盘**：路径含系统 ANSI 代码页无法表示的字符时自动注入 `chcp 65001 >nul` 并以 UTF-8 写入；
6. **可选保留目录白名单（`UPDATE_PRESERVE_DIRS` / `preserve_dirs`，1.7.0）**：仅接受合法单段一级子目录名（拒绝裸字符串、路径符、`..`、cmd 元字符、尾随点/空格与 Windows 保留名；入口规范化去尾斜杠并拒绝裸盘符根目录），在快照、`/e /purge` 覆写（双边排除 `%TARGET%` 与 `%STAGE%`）和失败回滚（双边排除 `%TARGET%` 与 `%SNAPSHOT%`）三条 `robocopy` 命令中注入 `/XD`；默认空元组时产出脚本与既有版本完全一致。

## 接入步骤

1. 在工具参数卡 `src/app_params.py` 填写 `APP_ID`、`REPO_OWNER`、`REPO_NAME`、`EXE_NAME` 与 `VERSION`；
2. 启动期先执行 `sweep_stale_update_dirs(extra_dirs=[UPDATE_DIR])`，再调用 `pop_failed_update_note(UPDATE_DIR, log=log)` 提示上次失败结果；
3. 配合 `update_ui.run_check_flow` 与 `update_ui.run_download_dialog` 提供统一交互，下载调用传入 `target_dir=APP_DIR`（就地运行目录）与 `require_frozen=True`；
4. 退出收尾处调用 `launch_pending_cmd(log=log)`；
5. 构建与 CI 运行 `python src/template/ota_test/run_local_ota_test.py --app-id <APP_ID>` 完成接缝验收，发版前经 `build_release/package_release.py` 打包并运行 `ota_test/run_local_ota_rehearsal.py` 完成真实候选包本地回环预演。
