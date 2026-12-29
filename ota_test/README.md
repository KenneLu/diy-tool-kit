# ota_test —— 本地 OTA 验收测试（模板自带）

**无网络、无真应用、无可见窗口**地跑完整个更新接缝：

```
下载(本地 fixture) -> sha256 -> 解压 -> 选包根 -> 生成替换 bat
  -> 等旧进程退出 -> 快照 -> robocopy /e /purge -> 启动新 exe -> 备份轮转 -> 收尾
```

用 `probe.vbs`（wscript，无控制台窗口）当替身 exe；断言新包落地、旧载荷被清理、旧版进
`_backup`、暂存被清理、`update.log` 出现 done。

## 为什么在模板仓

更新链是 5 个托盘工具共用的公共模块；接缝测试必须只有一份，否则各工具各写一套、各自漂移。
工具仓只负责**调用**它。

## 运行

在借用模板的工具仓根目录（模板落在 `src/template/`）：

```bat
python src\template\ota_test\run_local_ota_test.py
python src\template\ota_test\run_local_ota_test.py --app-id reme-helper
```

`--app-id` 只影响合成包的目录名，让测试贴近该工具的真实发布布局。**完整替换链固定用
`probe.vbs` 当替身**：不能用真实 exe 名——真机可能正跑着同名进程，替换 bat 的“等旧进程
退出”会一直等它（产品行为正确，测试里是死等）。构建脚本与 CI 应跑同一条命令。

## 覆盖

1. 包根解析：稳定 `<APP_ID>/`、任意单一目录名、扁平 zip、歧义（两个目录都含 exe）、
   缺 exe —— 后两者必须 fail-closed；
2. 完整替换链（真 `download_and_prepare()` + 真渲染 bat）；
3. 可选保留目录白名单 `preserve_dirs`（跳过快照拷贝、防止 `/e /purge` 删除或新包同名占位目录覆盖、失败回滚保护及非法目录名 fail-closed）；
4. 缺 exe 的包在生成替换脚本之前就中止（绝不进“退出后才失败”的路径）。

## 两档本地免推真包 OTA 预演（`run_local_ota_rehearsal.py`）

除上述合成 `probe.vbs` 接缝验收外，模板另提供面向**真实本地候选 `.zip` 发布包**的两档回环 HTTP 预演（无外网、免推 GitHub、免烧 Tag）：

1. **第一档 · 全自动无头真包预演（随时可跑，已接入 `preflight.py` 与 `release.yml`）**：

```bat
python src\template\ota_test\run_local_ota_rehearsal.py ^
  --tool-dir . ^
  --zip release\<APP_ID>-<VERSION>-windows-x64.zip ^
  --smoke-arg=--smoke
```

自动读取工具 `src/app_params.py` 的 `UPDATE_PRESERVE_DIRS`，起本地 `127.0.0.1` 模拟源走真实 `check_update → download_and_prepare → SHA-256 / Zip Slip / apply.bat /XD → robocopy 快照与铺设 → PE FileVersion 核验 → 隔离 --smoke 验活`，不干扰桌面活实例、不碰真实 `%LOCALAPPDATA%`。

2. **第二档 · 人工肉眼交互预演（`--interactive`，支持 `--slow-kbps` 温和限速）**：

```bat
python src\template\ota_test\run_local_ota_rehearsal.py ^
  --interactive ^
  --tool-dir . ^
  --old-dir <既有旧版安装目录> ^
  --zip release\<APP_ID>-<VERSION>-windows-x64.zip ^
  --serve-version 9.9.9 ^
  --slow-kbps 4096
```

先检测桌面是否正运行同名正式进程并提示先退出（生产批处理按 `imagename` 等退出），在隔离沙盒复制旧版（跳过大体积保留目录、改埋轻量哨兵）并注入 `<APP_UC>_DATA_DIR` 与 `<APP_UC>_UPDATE_BASE_URL` 启动沙盒旧版真实 `.exe`，供人工点托盘完整体验进度条弹窗、无黑窗替换、保留目录完好与新版重启；完成后回车自动向 `<DATA_DIR>/<APP_ID>/quit.request` 投递退出信号并验哨兵清场（前提：`--old-dir` 须包含 `update_helper >= 1.8.0` 才支持本地回环源；若工具尚未接入 `quit.request` 监听，按终端提示从托盘手动退出即可继续验哨兵与清场）。

## 不覆盖（由发布侧门禁负责）

- 真实 GitHub 远端网络与限频行为——由 `tests/test_update_helper.py` 模拟桩与实际 Release 验证；
- “旧版更新器装新版”的跨版本行为：修复版无法修运行中的旧更新器，旧版必须手动换一次；
  之后用修复版自身做下一次发布的跨版本验收。
