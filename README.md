# PS Patch System 中文自动构建与补丁整合库

本项目通过 GitHub Actions **每 6 小时自动监控**以下三个上游仓库，自动完成**源码 UTF-8 中文修复、WebUI 汉化重编译**，以及**全量历史 XML + GTA VI (VI-Patch) XML 的增量中文化与重新打包**：

- 核心框架：[illusionyy/ps-patch-system](https://github.com/illusionyy/ps-patch-system)（Apache-2.0）
- 游戏补丁库：[illusionyy/PS-Game-Patch](https://github.com/illusionyy/PS-Game-Patch)（包含 `1792785960` 历史全量底包及后续更新）
- GTA VI 专项补丁：[ZiZc3/VI-Patch](https://github.com/ZiZc3/VI-Patch)（`PPSA38500.xml` 自动并入 `xml_prospero`）

## 核心特性

1. **修复原版中文乱码问号**：移除上游 `patch-web/main.cpp` 中将非 ASCII 字符替换为 `?` 的限制，补全单引号转义与 `Note` 多行 `\n` 自动换行渲染，并完整汉化 WebUI、全局设置项、PS5 快捷方式与系统通知。
2. **全量历史 XML + VI-Patch 中文整合**：已内置完成 `1792785960` 全部 785 个 XML（去重 515 条）与 `VI-Patch` 21 条补丁的人工精校级中文词典，游戏名采用 `中文译名 (原英文名)` 双语格式，兼顾阅读与检索。
3. **补丁开关 Hash 永不漂移**：通过 `translations/*.json` 持久化词典锁定译文，上游更新时仅对新增词条增量翻译，确保主机 `!_settings.xml` 中的已启用开关不会因重新翻译而失效。
4. **严格零篡改校验**：翻译流程仅修改 `<Metadata>` 的 `Title`、`Name`、`Note` 属性，并通过脚本断言全部 `<PatchList>/<Line>` 地址与字节码 100% 一致。

## 快捷下载（永久最新直链）

| 下载项 | 适用场景 | 永久最新直链 |
| :--- | :--- | :--- |
| **`PPSA38500.xml`** | **仅更新 GTA VI (VI-Patch)（日常推荐，免解压）**，直接覆盖到 `/data/user/patches/xml_prospero/` | [下载最新 PPSA38500.xml](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/PPSA38500.xml) |
| **`vi-patch-zh.zip`** | 仅更新 VI-Patch 独立压缩包（保留 `patches/xml_prospero/` 目录结构） | [下载最新 vi-patch-zh.zip](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/vi-patch-zh.zip) |
| **`patch1-zh.zip`** | **首次安装 / 全量补丁库**（含历史 `1792785960` 全部游戏 + VI-Patch，共 786+ XML） | [下载最新 patch1-zh.zip](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch1-zh.zip) |
| **PS5 汉化 Payload** | PS5 注入用（压缩加载版 / 未压缩备用） | [loader-prospero.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-loader-prospero.elf) / [bundle-prospero.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-prospero.elf) |
| **PS4 汉化 Payload** | PS4 注入用（压缩加载版 / 未压缩备用） | [loader-orbis.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-loader-orbis.elf) / [bundle-orbis.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-orbis.elf) |

## 使用方法

前往本仓库的 **[Releases](../../releases/latest)** 下载最新版本全家桶：

1. **上传中文补丁 XML**：解压 `patch1-zh.zip`，通过 FTP 将 `patches/` 目录下的内容上传到主机 `/data/user/patches/`（PS4 用 `xml_orbis`，PS5 用 `xml_prospero`）。
2. **注入汉化版 Payload**：启动 `elfldr` 后，向主机 `9021` 端口发送对应平台的 `.elf`：
   - **PS4**：`patch-bundle-loader-orbis.elf`（解压异常时改用 `patch-bundle-orbis.elf`）
   - **PS5**：`patch-bundle-loader-prospero.elf`（解压异常时改用 `patch-bundle-prospero.elf`）
3. **打开管理界面**：在主机浏览器访问 `http://127.0.0.1:23900`（或电脑/手机访问 `http://<主机IP>:23900`）。
4. **GTA VI 特别提示**：使用 `PPSA38500` 的 XML 补丁时**不要**同时注入 `vi-patch.elf`；开启 `60 FPS` 或 `40 FPS` 补丁需同步在“设置”中开启 **强制开启 120Hz 输出**。

## 翻译凭据与公开仓库安全说明

- **默认零密钥模式（推荐，零泄露风险）**：Workflow 已声明 `permissions: models: read`，在未配置任何外部 Secret 时，若上游出现新增英文词条，会自动通过内置 `GITHUB_TOKEN` 调用 **GitHub Models** 完成增量翻译。
- **可选自定义模型 API**：如需指定自己的 OpenAI 兼容模型，可在 `Settings → Secrets and variables → Actions` 中添加 `LLM_API_KEY`、`LLM_API_URL`、`LLM_MODEL`。本工作流**不监听 `pull_request` / `pull_request_target`**，外部 Fork PR 无法执行脚本或读取 Secrets。
- **在线人工校对**：直接在 GitHub 网页编辑 `translations/titles.json`、`names.json` 或 `notes.json` 并提交至 `main`，即可自动触发重新打包发版。

## 致谢与声明

本项目仅提供自动化中文化构建脚本、翻译词典与编译产物，全部底层技术与补丁数据均归原仓库作者及社区贡献者所有，遵循各自上游仓库对应的开源许可协议。
