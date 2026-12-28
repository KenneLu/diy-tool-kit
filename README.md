# diy-tool-kit —— DIY 工具模板：公共模块多工具复用 + 一致性检查

> 原名 `my-diy-tool-template`，2026-10-19 更名为 **`diy-tool-kit`**（旧地址自动跳转）。

> DIY 小工具（托盘/GUI/命令行）的**共享模块库**：一套公共模块，多个工具以 **git submodule 借条**复用——
> 改一次、全家生效，不再有 N 份拷贝的人工同步。一致性由 `sync_check.py`（借条检查）把关。

## 快速接入（首屏）

**拉取本库（含子模块）**：

```bash
git clone --recurse-submodules <本库 git 地址>
```

> 忘了 `--recurse-submodules`、模块目录为空？补救：
>
> ```bash
> git submodule update --init
> ```

**在你的工具仓里挂借条**（把公共模块落到 `src/template/`，import 面恒为 `template.*`）：

```bash
git submodule add <本库 git 地址> src/template
```

之后工具业务代码直接 `from template.appconfig import ...`、`from template.paths import ...`——
本库对工具的 import 面完全透明，业务代码一行不改。

## 参数卡（工具差异只住一处）

工具的差异参数（托盘显示名、版本号、图标、GitHub 仓库坐标等）**不改公共模块**，而是写在工具
自持的**参数卡** `src/app_params.py`（放在借条外，工具自己保管）。公共模块 `appconfig` 运行时
`try: import app_params` 读取覆盖；无参数卡时用出厂默认值（kit 自身始终可独立 import）。

```python
# src/app_params.py（示例）
APP_ID = "my-tool"
APP_NAME = "我的工具"
VERSION = "1.0.0"
```

可覆盖键与默认值见 [appconfig](appconfig/README.md)。

## 仓库内容

- **代码**：16 个公共模块（位于仓库根）+ 2 个模板自有件（[baseline](baseline/README.md) 仓库基线规范、
  [build_release](build_release/README.md) 构建与发版脚手架，内含 `version_file.py` 版本元数据写入器）+ 各模块 README。
- **验收**：[ota_test/](ota_test/README.md) —— 模板自带的本地 OTA 验收测试（无网络、无真实应用）；
  工具仓构建与 CI 直接调用。
- **规范**：[docs/README.md](docs/README.md)（公共规范 + 工具类型规范索引）+ 本 README + [CHANGELOG.md](CHANGELOG.md)。旧版综合规范保留在 [docs/归档/](docs/归档/)。
- **检查**：[sync_check.py](sync_check.py)（submodule 借条与临时校验封装一致性检查）+ [repo_gate.py](repo_gate.py)（工具仓只读工程合规校验）。

## 模块索引

| 模块 | 能力 |
|---|---|
| [appconfig](appconfig/README.md) | 参数区（参数卡机制：出厂默认值 + `app_params` 覆盖，含 `AUTOSTART_TARGET`） |
| [paths](paths/README.md) | 数据区 / 播种 / 日志目录迁移 / 稳定安装位 / 数据根重定向 / exe 防删句柄 |
| [config_kit](config_kit/README.md) | 线程安全原子 JSON 配置读写（UTF-8 无 BOM、保活未知键、敏感键写入阻断） |
| [temp_kit](temp_kit/README.md) | 按工具隔离的临时目录四层清理与单件崩溃日志轮转（精确释放目录内日志句柄） |
| [autostart](autostart/README.md) | 开机自启三件套（支持 `AUTOSTART_KEY` 与 `stable`/`runtime` 路径策略透传） |
| [update_helper](update_helper/README.md) | 在线更新三段式（查→下→换，含 Zip Slip 校验、快照失败中止、防重入锁与多语言提示） |
| [update_ui](update_ui/README.md) | 统一更新交互（检查消息编排 + 下载进度弹窗 → 立即更新 / 稍后更新） |
| [mcp_kit](mcp_kit/README.md) | 模型上下文协议服务公共层（协议循环 + 生成器 + 薄适配） |
| [i18n](i18n/README.md) | 轻量中英双表（数据驱动、`zh` 基准表回退） |
| [icons](icons/README.md) | 构建期双 `.ico`、分层状态帧与统一右下角隧道在线角标（`draw_tunnel_badge`） |
| [tray_kit](tray_kit/README.md) | 单实例互斥体 / `show.request` 静默移交 / `--quit` / 令牌掩码 / 线程安全签名重画 / 退出确认 |
| [tray_icons](tray_icons/README.md) | 托盘状态贴图运行时线程安全加载（按 DPI 选档与外置目录覆盖） |
| [log_kit](log_kit/README.md) | 滚动日志 1 MB × 3（fail-safe 退化 + 打开日志目录） |
| [service_link](service_link/README.md) | 线程安全服务所有权状态机（唯一性、收养恢复、防抖与有界清理） |
| [tunnel_kit](tunnel_kit/README.md) | 基于 OpenSSH 的 SSH 反向隧道管理（单/多目标编排、`~/.ssh/config` 主机发现、私钥/Agent 扫描、先探后等自愈与精确停止） |
| [tunnel_ui](tunnel_ui/README.md) | 统一 OpenSSH 隧道交互（设置页 `TunnelTabFrame` + 主机发现勾选导入弹窗 + 托盘子菜单 `build_tunnel_menu_items`） |
| [baseline](baseline/README.md) | 仓库基线件规范（双语 README / CHANGELOG / LICENSE / `.gitignore`） |
| [build_release](build_release/README.md) | 构建脚本、发版脚本与 GitHub Actions 工作流脚手架 |

## 一致性检查（sync_check 与 repo_gate）

1. `sync_check.py` 对每个工具仓的 `src/template` 借条做两条检查：
   - **指针落后**（黄，不阻断）：借条钉住的 commit 落后于本库最新 ⇒ `[LAG]`，是否升级按需决策；
   - **私改**（红，阻断）：借条工作树有未提交改动 `[LOCAL-MOD]`，或借条 HEAD 与记录 gitlink 不一致 `[POINTER-MOVED]`。
2. `repo_gate.py` 对工具仓执行 6 项只读工程合规校验（CI 测试全覆盖、git 追踪卫生、版本与文档同步、双语词表齐平与混排空格、`.bat` 字节卫生与全路径命令、`tests/_cleanup.py` 跨仓一致）。

```bash
python sync_check.py --roots <工具仓名>   # 或不带 --roots，查与本库同级的全部工具仓
python repo_gate.py --roots <工具仓名>    # 只读工程合规校验
```

## 工程规范

规范按“公共规范 + 工具类型”分层，入口见 **[docs/README.md](docs/README.md)**：

- [公共规范](docs/公共规范.md)：所有工具都必须遵守；
- [托盘工具](docs/工具类型/托盘工具.md)：托盘/GUI/自启/更新器/服务/隧道；
- [命令行工具](docs/工具类型/命令行工具.md)：无托盘、按需运行、打包 exe、无 Python 用户环境；
- [归档](docs/归档/)：旧版综合规范，仅作历史参考。

规范与实现冲突时以公共规范为准，回改实现并登记；不采用项必须写明原因和触发条件。

优先级：**公共规范 > 工具类型规范 > 归档参考 > 模块 README**。模块 README 只解释模块自身，不覆盖规范。

迁移与工具对照（含四个既有工具和旧规范映射）见 [docs/迁移与工具对照.md](docs/迁移与工具对照.md)。

## 两条红线（违者必翻车）

1. **实例隔离**：测试 / 工具链实例必须 `<APP>_DATA_DIR` 重定向独立数据区，严禁与常驻实例共享任何落盘文件。
2. **路径只出自 paths**：任何模块禁止自己拼 config / log / update 路径。
