# build_release —— 构建与发版脚手架

## 定位

提供统一的本地构建脚本与 GitHub Actions 工作流脚手架：

1. **`build.bat`**：按「编译检查 → 模板一致性检查 → 单元测试 → 本地 OTA 验收 → PyInstaller 打包 → 交付物核对 → 冻结冒烟」顺序执行，每一步失败均返回非 0；
2. **`package_release.py`（单源打包与门禁）**：纯标准库确定性组装 `.zip` 与 `.sha256`（支持 `--layout nested|flat` 与 `--forbid-glob` 禁带文件检查），同源调用 `update_helper` 布局/Zip Slip 校验并用 `version.dll` 核验 PE `FileVersion`，本地预检与远端 `release.yml` 调同一份脚本，杜绝双轨漂移；
3. **`preflight.py`（改版本号与发版前的本地同源预检）**：一键校验干净工作区、模板子模块远端可达、`sync_check` + `repo_gate`、英文区域（`en_US.UTF-8`）构建（支持 `--build-arg` 透传 `release` 等构建参数）、单源打包门禁、第一档本地真包 OTA 预演，以及可选的远端 `HEAD` CI 绿灯与远端 Tag 查重（支持 `--pre-bump` 在改版本号前校验 `main` 远端 CI 而不误报旧 Tag 已存在）；
4. **`release.bat` + `workflows/`**：`release.bat` 默认执行脏工作区/未追踪文件拦截、上游同步校验、本地与远端 Tag 查重、调用 `preflight.py --check-remote-ci` 确认本地预检与远端 CI 全绿后再打推 `v<semver>`（提供 `--dry-run` / `--skip-preflight` / `--skip-ci-check` 显式开关）；`release.yml` 支持手动 `workflow_dispatch` 免 Tag 远端预构建上传产物，仅在推送 `v*` 标签时正式发布 GitHub Release。

## 改版本号前验证闭环（标准发版顺序）

`build.bat` 保持轻量化（不塞入 zip 打包与真包模拟升级）。因修改版本号与打推 Tag 均不可逆，正式发版统一遵循以下顺序：

1. **保持旧版本号、改动挂 `## Unreleased`**：完成代码修复与单测后先不改 `VERSION`；
2. **本地同源预检**：运行 `python src\template\build_release\preflight.py --tool-dir .`（含英文区域构建、`package_release.py` 单源打包与第一档无头本地模拟升级）；
3. **远端免 Tag 验证**：先推 `main`（仍为旧版本号、不打 Tag），确认远端 `tests.yml` 与手动触发的 `workflow_dispatch` `release.yml` 均在 `windows-latest` 上跑绿（可用 `preflight.py --skip-build --check-remote-ci --pre-bump` 自动核验）；
4. **确认全绿后再改版本号与发布**：按《公共规范》§9.1 默认只 `+0.0.1` 修改版本号、将 `CHANGELOG.md` 的 `## Unreleased` 转正为新版本，提交并推 `main`，待 `tests.yml` 全绿后运行 `release.bat` 或打推 `v<VERSION>` 完成正式发布。

## 版本解析与递增规则

- **递增纪律（《公共规范》§9.1）**：常规发版默认只递增修订号（`+0.0.1`）；若评估改动幅度达到 `+0.1.0`（或更大），须先向用户提出并获明确认同，未获明确认同仍按 `+0.0.1` 执行；开发期改动先挂 `CHANGELOG.md` 的 `## Unreleased`。
- **两步式解析**：

```bat
for /f "tokens=2 delims==" %%a in ('%SystemRoot%\System32\findstr.exe /b /c:"VERSION = " src\app_params.py') do set VERSION=%%a
if defined VERSION for /f "tokens=1" %%a in ("%VERSION:"=%") do set VERSION=%%a
```

- 禁止使用 `"tokens=2,*"`：它会把行尾注释吞进版本号并破坏发布路径；
- 端到端回归：`python build_release/verify_build_bat.py` 用真实 `cmd.exe` 执行替换占位符后的 `build.bat`，验证正常解析、预置同版本目录重建清理、反向旧写法拦截、`.bat` 字节卫生与 `release.bat` 标签查重逻辑。

## 命名与版本元数据规则

安装目录、可执行文件名与发布 zip 内层目录均不携带版本号，确保快捷方式、开机自启与在线更新路径长期稳定。版本号仅出现在：

1. **可执行文件 PE 属性**：由 `version_file.py` 生成 PyInstaller `--version-file`，写入 `FileVersion` 与 `ProductVersion`，发版前精确断言 `FileVersion` 等于 `<version>` 或 `<version>.0`；
2. **发布资产文件名**：`<APP_ID>-<version>-windows-x64.zip` 及其同名 `.sha256`。

发布 zip 推荐采用唯一稳定目录 `<APP_ID>/`（也兼容扁平 zip）；更新器通过 `update_helper.resolve_staged_dir()` 按内容解析包根。

## 接入步骤

1. 复制 `build.bat`、`release.bat` 到工具仓根目录，复制 `workflows/` 到 `.github/workflows/`；
2. 替换 `<APP_ID>`、`<APP_ID_UC>`、`<COMPANY>` 占位符，保持版本号单一事实源在 `src/app_params.py`；
3. 将运行与打包依赖写入 `requirements.txt` 入库（供 CI `cache: pip` 使用）；
4. 对含在线更新的工具保留 `python src/template/ota_test/run_local_ota_test.py --app-id <APP_ID>` 本地验收；
5. 根据工具实际裁剪冻结冒烟（冒烟与自检为只读动作，严禁启停本机常驻服务）。

## 注意事项

- `.bat` 文件严格保持 CRLF、无 TAB、纯 ASCII，外部系统命令使用 `%SystemRoot%\System32\...` 全路径；
- PyInstaller 配合 `--specpath build` 时，相对 `--add-data` 与 `--version-file` 会相对 spec 目录解析，须传绝对路径；
- `robocopy` 返回码 `0`–`7` 均表示成功，`>= 8` 为失败；
- CI runner 标准输出为管道，设置 `PYTHONUTF8=1` 防止中文输出编码异常。
