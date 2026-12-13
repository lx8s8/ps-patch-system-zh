# PS Patch System 中文自动构建与补丁整合库

GitHub Actions 每 6 小时检查以下来源，按需重新编译中文程序或更新补丁包。

- [NeoEnabler 中文库](https://github.com/lx8s8/NeoEnabler-zh) 自动跟踪 [gasb07/NeoEnabler 的 XML](https://github.com/gasb07/NeoEnabler/tree/main/xml)，保留中文版的地区和整合包适配。

- 核心框架：[illusionyy/ps-patch-system](https://github.com/illusionyy/ps-patch-system)（Apache-2.0）
- 游戏补丁库：[illusionyy/PS-Game-Patch](https://github.com/illusionyy/PS-Game-Patch)（包含 `1792785960` 历史全量底包及后续更新）
- GTA VI 专项补丁自动跟踪上游最新正式 Release 的 XML/ZIP 补丁附件（兼容附件改名、裸 XML、多版本合并 XML 与未附带 XML 时的回退探测）。 [ZiZc3/VI-Patch Releases](https://github.com/ZiZc3/VI-Patch/releases)

## 核心特性

1. **修复原版中文乱码问号**：移除上游 `patch-web/main.cpp` 中将非 ASCII 字符替换为 `?` 的限制，补全单引号转义与 `Note` 多行 `\n` 自动换行渲染，并完整汉化 WebUI、全局设置项、PS5 快捷方式与系统通知。
2. **全量历史 XML + VI-Patch 中文整合**：全量包保留历史 `1792785960` 补丁库，GTA VI 部分集成最新游戏版本。VI-Patch 独立包收录同一上游附件里的所有版本，并提供可直接安装的多版本 XML。游戏名使用 `中文译名 (原英文名)` 双语格式。
3. **通过词典稳定补丁开关 Hash**：通过 `translations/*.json` 持久化已保存的译文，上游更新时仅翻译未命中词典的词条，避免已收录的补丁开关因自动重译而改变 Hash。
4. **严格零篡改校验**：翻译流程仅修改 `<Metadata>` 的 `Title`、`Name`、`Note` 属性，并通过脚本断言全部 `<PatchList>/<Line>` 地址与字节码 100% 一致。
5. **本机游戏自动置顶、未安装归并折叠与多源版本识别**：
   - WebUI 在 PS4/PS5 列表页自动识别本机已安装游戏（综合读取 `appinfo.db` / `app.db`（支持 WAL/锁冲突只读回退与 PS5 `tbl_contentinfo`）、内置/外置硬盘目录、`param.sfo` / `param.json` 及 PS4 `patch.pkg` / `app.pkg` 明文头），将本机游戏置顶并显示版本号与补丁匹配状态；
   - 其余未安装游戏默认折叠并按游戏名归并多地区 Title ID（搜索时自动展开命中项），同时改用轻量 XML 摘要缓存大幅提升 PS4 大量补丁文件下的列表与开关响应速度；
   - 详情页精确区分“未安装 / 已安装未读到版本 / 已安装具体版本”，匹配版本及适用模式匹配补丁默认展开，也可通过下拉框手动切换其他版本。
6. **PS5 的 120Hz 游戏白名单**。在 PS4 或 PS5 分类的本机游戏列表里勾选 **强制 120Hz**，选择按 Title ID 保存，游戏下次启动时生效。旧版全局开关升级后需要重新按游戏勾选。

## 快捷下载（永久最新直链）

| 下载项 | 适用场景 | 永久最新直链 |
| :--- | :--- | :--- |
| **[神秘海域：德雷克合集 · 亚洲版 1.02](https://github.com/lx8s8/NeoEnabler-zh/blob/main/assets/CUSA01399.xml)** | 三部各有 1440p、1620p、1800p、4K、4K（8 GiB） | [下载 CUSA01399.xml](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/CUSA01399.xml) |
| **[尼尔：机械纪元 · 港版 1.04](https://github.com/lx8s8/NeoEnabler-zh/blob/main/xml-zh/CUSA06592.xml)** | 标准版与整合包共用 1440p、1620p、1800p，包含离线结局 E | [下载 CUSA06592.xml](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/CUSA06592.xml) |
| **`PPSA38500.xml`** | 适用于 VI-Patch 支持的最新 GTA VI 游戏版本，可下载单文件直接覆盖 | [下载最新 PPSA38500.xml](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/PPSA38500.xml) |
| **`vi-patch-zh.zip`** | 包含可直接安装的多版本 XML，以及 `<游戏版本>/PPSA38500.xml` 单版本目录 | [下载最新 vi-patch-zh.zip](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/vi-patch-zh.zip) |
| **`patch1-zh.zip`** | 首次安装或全量更新。GTA VI 部分采用 VI-Patch 支持的最新游戏版本 | [下载最新 patch1-zh.zip](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch1-zh.zip) |
| **PS5 汉化 Payload** | PS5 注入用（压缩加载版 / 未压缩备用） | [loader-prospero.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-loader-prospero.elf) / [bundle-prospero.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-prospero.elf) |
| **PS4 汉化 Payload** | PS4 注入用（压缩加载版 / 未压缩备用） | [loader-orbis.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-loader-orbis.elf) / [bundle-orbis.elf](https://github.com/lx8s8/ps-patch-system-zh/releases/latest/download/patch-bundle-orbis.elf) |

全量包已合并 [NeoEnabler 中文 XML](https://github.com/lx8s8/NeoEnabler-zh/tree/main/xml-zh)。[完整支持清单](https://github.com/lx8s8/NeoEnabler-zh/blob/main/docs/GAMES-zh.md)随补丁库更新。分辨率选项的 Pro、8 GiB 和 120 Hz 要求以各档说明为准。

## 神秘海域：德雷克合集 · 亚洲版 CUSA01399

适用于 1.02，需配合 NeoEnabler。备份同名文件后，将独立 XML 放到 `/data/user/patches/xml_orbis/`。也可从全量包安装。PS5 Pro 上三部均短测过 1440p，第一部另测普通 4K。其他档位待实测。

## 尼尔：机械纪元 · 港版 CUSA06592

| 安装方式 | 版本识别 | 三档验证情况 |
| --- | --- | --- |
| 标准版 1.04 | 游戏或更新版本为 1.04 | 可匹配，原版程序待实机验证 |
| 整合包 1.04 | 界面可能显示 1.00，元数据 `VERSION` 为 01.04 | PS5 Pro 空间站短测通过，战斗和长时间运行待验证 |

备份同名文件后，把独立 XML 放入 `/data/user/patches/xml_orbis/`，也可直接使用全量包。用 Pro 模式，每次只选一档，切换后彻底退出并重启游戏。仅检测到 1.00 时不加载三档。

## 使用方法

前往本仓库的 **[Releases](../../releases/latest)** 下载最新版本全家桶：

1. **上传中文补丁 XML**：解压 `patch1-zh.zip`，通过 FTP 将 `patches/` 目录下的内容上传到主机 `/data/user/patches/`（PS4 用 `xml_orbis`，PS5 用 `xml_prospero`）。
2. **注入汉化版 Payload**：启动 `elfldr` 后，向主机 `9021` 端口发送对应平台的 `.elf`：
   - **PS4**：`patch-bundle-loader-orbis.elf`（解压异常时改用 `patch-bundle-orbis.elf`）
   - **PS5**：`patch-bundle-loader-prospero.elf`（解压异常时改用 `patch-bundle-prospero.elf`）
3. **打开管理界面**：在主机浏览器访问 `http://127.0.0.1:23900`（或电脑/手机访问 `http://<主机IP>:23900`）。
4. **GTA VI 多版本安装**。从 `vi-patch-zh.zip` 取出 `patches/xml_prospero/PPSA38500.xml`，上传到 `/data/user/patches/xml_prospero/`。这一个文件可让 WebUI 查看所有收录版本。也可以从版本目录取出 `PPSA38500.xml`，或把带版本号的附件重命名为这个文件名，只安装单个版本。全量更新会覆盖为最新版 XML，需要多版本时再覆盖安装独立包中的文件。使用 GTA VI XML 补丁时避免同时注入 `vi-patch.elf`。开启 `60 FPS` 或 `40 FPS` 时，在 PS5 的本机游戏列表给 GTA VI 勾选 **强制 120Hz**，然后重启游戏。

工作流在 VI-Patch Release 标签或 XML 附件指纹变化时重建补丁包。脚本自动兼容上游改名 ZIP、单/多裸 XML、Windows 反斜杠路径、嵌套 ZIP 及多版本单 XML，按 `<TitleID>` 与 `<Metadata AppVer>` 提取并按版本号数字分段排序；若最新 Release 暂未附带 XML，会自动短时重试并在历史完整 Release 与仓库源码 XML 间回退。后续上游增减版本或调整目录结构时，独立包会自动收录全部版本，全量包会自动选用最新版本。

## NeoEnabler 自动更新

每轮依次执行[增量翻译](../../actions/workflows/translate-neo.yml)、[中文库同步](https://github.com/lx8s8/NeoEnabler-zh/actions/workflows/sync-xml.yml)和[整包发布](../../actions/workflows/sync-and-release.yml)。需要提前更新时也可按此顺序手动运行，等上一步成功再继续。定时任务延迟时，下一轮会重新检查。

- 自动翻译只处理新出现的游戏标题、选项名和说明。已有中文词条优先复用。缺译时保留上次通过校验的中文库。
- 打包按中文 XML 目录的内容判断是否有更新。每次使用固定的提交快照，核对索引和本地适配，发布成功后才记录目录版本。仅修改说明文档不会重打包。
- 主机离线时仍需手动下载 [最新全量包](../../releases/latest/download/patch1-zh.zip)。更新前备份原有 XML 和设置。

## 人工校对

人工校对可直接编辑 `translations/titles.json`、`translations/names.json` 或 `translations/notes.json`，提交到 `main` 后会触发重新打包。

## 致谢与声明

本项目仅提供自动化中文化构建脚本、翻译词典与编译产物，全部底层技术与补丁数据均归原仓库作者及社区贡献者所有，遵循各自上游仓库对应的开源许可协议。
