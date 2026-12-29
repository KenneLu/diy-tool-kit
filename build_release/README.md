# build_release —— 构建与发版脚手架

## 定位

提供统一的本地构建脚本与 GitHub Actions 工作流脚手架：

1. **`build.bat`**：按「编译检查 → 模板一致性检查 → 单元测试 → 本地 OTA 验收 → PyInstaller 打包 → 交付物核对 → 冻结冒烟」顺序执行，每一步失败均返回非 0；
2. **`release.bat` + `workflows/`**：`release.bat` 校验并推送 `v<semver>` 标签；`release.yml` 在干净检出上构建、生成 zip 与 `.sha256` 并发布 GitHub Release；`tests.yml` 对每次 push 与 PR 自动执行全量测试与本地 OTA 验收。手动触发 `workflow_dispatch` 只上传工件不发布 Release。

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
