#!/usr/bin/env python3
"""
对上游 illusionyy/ps-patch-system 源码应用 UTF-8 中文支持修复与界面汉化（幂等）。
核心修复：
  1. 移除 patch-web/main.cpp 中 he() 将所有非 ASCII 字节(>127)替换为 '?' 的逻辑；
  2. 补齐单引号转义，并为 Note 字段增加字面量 '\\n' 转 '<br>' 换行渲染；
  3. 设置页面语言为 zh-CN 并补充中文字体回退栈；
  4. 汉化 WebUI 文案、PS5 桌面快捷方式名称及系统通知提示。
  5. 在 WebUI 中识别已安装版本，并支持手动查看其他补丁版本。
"""

from pathlib import Path
from shutil import copyfile
import sys


def replace_exact(path: Path, old: str, new: str, required: bool = True, label: str = "") -> bool:
    """精确替换单处源码锚点，支持幂等重跑。"""
    text = path.read_text(encoding="utf-8")
    if new in text:
        return True
    if old not in text:
        msg = f"锚点未找到 [{label or path.name}]: {path}"
        if required:
            raise RuntimeError(f"{msg}\n--- 期望匹配片段 ---\n{old}")
        print(f"[WARN] {msg}（可选汉化项已跳过）")
        return False
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return True


def replace_all_exact(path: Path, old: str, new: str, required: bool = False, label: str = "") -> int:
    """精确替换多处相同源码锚点，支持幂等重跑。"""
    text = path.read_text(encoding="utf-8")
    if old not in text:
        if new in text:
            return 0
        msg = f"锚点未找到 [{label or path.name}]: {path}"
        if required:
            raise RuntimeError(f"{msg}\n--- 期望匹配片段 ---\n{old}")
        print(f"[WARN] {msg}（可选汉化项已跳过）")
        return 0
    count = text.count(old)
    path.write_text(text.replace(old, new), encoding="utf-8")
    return count


def add_game_version_picker(web_cpp: Path) -> None:
    header = "installed_game_version.hpp"
    copyfile(Path(__file__).with_name(header), web_cpp.with_name(header))
    replace_exact(
        web_cpp,
        '#include "../shared/patch-common.h"',
        f'#include "../shared/patch-common.h"\n#include "{header}"',
        label="接入本机游戏版本",
    )
    replace_exact(
        web_cpp,
        """    std::string build_file_page(const fs::path& subdir,
                                const std::string& fname,
                                const std::vector<fs::path>& all_dirs) const""",
        """    std::string build_file_page(const fs::path& subdir,
                                const std::string& fname,
                                const std::vector<fs::path>& all_dirs,
                                const std::string& requested_version) const""",
        label="详情页版本参数",
    )
    replace_exact(
        web_cpp,
        '''                            resp = http_resp(200, "text/html; charset=utf-8", build_file_page(subdir, target_fname, dirs));''',
        '''                            const auto params = parse_qs(qs);
                            const auto selected = params.find("view_version");
                            const auto requested = selected == params.end() ? std::string() : selected->second;
                            resp = http_resp(200, "text/html; charset=utf-8", build_file_page(subdir, target_fname, dirs, requested));''',
        label="读取手动选择的版本",
    )
    replace_exact(
        web_cpp,
        """                      ".patch-card{background:var(--surface);border:1px solid var(--border);\"""",
        """                      ".version-picker{margin-bottom:14px;color:var(--txt-dim)}"
                      ".version-picker form{display:flex;align-items:center;flex-wrap:wrap;gap:8px}"
                      ".version-picker select.browser-default{width:auto;height:32px;color:var(--txt);"
                      "background:var(--surface2);border:1px solid var(--border)}"
                      ".patch-version>summary.section-header{font-size:14px;color:var(--txt)}"
                      ".patch-card{background:var(--surface);border:1px solid var(--border);\"""",
        label="补丁版本分组样式",
    )
    replace_exact(
        web_cpp,
        r'''        for (const auto& key : order)
        {
            const std::string& title = key.first;
            const std::string& appVer = key.second;
            const auto& patches = groups.at(key);

            o << "<div class='section-header'>"
              << he(title.empty() ? "(no title)" : title)
              << " | <code class='code-font'>" << he(tid) << "</code>";
            if (!appVer.empty())
            {
                o << " | App Ver: <code class='code-font'>" << he(appVer) << "</code>";
            }
            o << "</div>\n";''',
        r'''        std::vector<std::string> versions;
        for (const auto& key : order)
        {
            if (game_version::is_numeric_version(key.second) &&
                std::find(versions.begin(), versions.end(), key.second) == versions.end())
            {
                versions.push_back(key.second);
            }
        }
        const auto installed = versions.empty() ? std::string() : game_version::installed_version(tid);
        const bool manual = std::find(versions.begin(), versions.end(), requested_version) != versions.end();
        const auto& selected_version = manual ? requested_version : installed;
        if (!versions.empty())
        {
            o << "<div class='version-picker'><p>本机版本："
              << he(installed.empty() ? "未知" : installed);
            if (!installed.empty() && std::find(versions.begin(), versions.end(), installed) == versions.end())
            {
                o << "（列表中无对应版本）";
            }
            o << "</p><form method='get'><label for='view-version'>查看补丁版本</label>"
                 "<select class='browser-default' name='view_version' id='view-version'>"
                 "<option value=''>自动识别</option>";
            for (const auto& version : versions)
            {
                o << "<option value='" << he(version) << "'" << (manual && version == requested_version ? " selected" : "")
                  << ">" << he(version) << "</option>";
            }
            o << "</select><button type='submit' class='btn-small'>查看</button></form></div>\n";
        }
        if (!selected_version.empty())
        {
            std::stable_partition(order.begin(), order.end(),
                                  [&](const auto& key) { return key.second == selected_version; });
        }

        for (const auto& key : order)
        {
            const std::string& title = key.first;
            const std::string& appVer = key.second;
            const auto& patches = groups.at(key);
            const bool expanded = versions.empty() || (!selected_version.empty() && appVer == selected_version);

            o << "<details class='patch-version'" << (expanded ? " open" : "") << ">\n"
              << "<summary class='section-header'>"
              << he(title.empty() ? "(无标题)" : title)
              << " | <code class='code-font'>" << he(tid) << "</code>";
            if (appVer == "mask")
            {
                o << " | 模式匹配";
            }
            else if (!appVer.empty())
            {
                o << " | 游戏版本: <code class='code-font'>" << he(appVer) << "</code>";
            }
            o << "</summary>\n";''',
        label="按本机版本展开补丁",
    )
    replace_exact(
        web_cpp,
        r'''                o << "</details>\n</div>\n";
            }
        }''',
        r'''                o << "</details>\n</div>\n";
            }
            o << "</details>\n";
        }''',
        label="结束版本分组",
    )
    replace_exact(
        web_cpp,
        '''                  << "&amp;ret=/" << he(dirname) << "/" << he(fname) << "'>"''',
        '''                  << "&amp;ret=/" << he(dirname) << "/" << he(fname)
                  << (manual ? "?view_version=" + he(requested_version) : "") << "'>"''',
        label="保留无 JavaScript 模式的手动选择",
    )


def apply_patches(repo_dir: Path) -> None:
    web_cpp = repo_dir / "patch-web/main.cpp"
    if not web_cpp.exists():
        raise FileNotFoundError(f"未找到上游源码文件: {web_cpp}")

    # 1. [必需] 修复 he()：放行 UTF-8 多字节字符，补全单引号转义，新增 he_note() 支持 \n 换行
    replace_exact(
        web_cpp,
        """static std::string he(const std::string& s)
{
    std::string o;
    for (unsigned char c : s)
    {
        if (c > 127)
        {
            o += '?';
            continue;
        }
        switch (c)
        {
            case '&':
                o += "&amp;";
                break;
            case '<':
                o += "&lt;";
                break;
            case '>':
                o += "&gt;";
                break;
            case '"':
                o += "&quot;";
                break;
            default:
                o += (char)c;
        }
    }
    return o;
}""",
        """static std::string he(const std::string& s)
{
    std::string o;
    o.reserve(s.size());
    for (unsigned char c : s)
    {
        switch (c)
        {
            case '&':
                o += "&amp;";
                break;
            case '<':
                o += "&lt;";
                break;
            case '>':
                o += "&gt;";
                break;
            case '"':
                o += "&quot;";
                break;
            case '\\'':
                o += "&#39;";
                break;
            default:
                o += (char)c;
        }
    }
    return o;
}

static std::string he_note(const std::string& s)
{
    std::string o;
    o.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i)
    {
        unsigned char c = (unsigned char)s[i];
        if (c == '\\\\' && i + 1 < s.size() && s[i + 1] == 'n')
        {
            o += "<br>";
            ++i;
            continue;
        }
        if (c == '\\n')
        {
            o += "<br>";
            continue;
        }
        switch (c)
        {
            case '&':
                o += "&amp;";
                break;
            case '<':
                o += "&lt;";
                break;
            case '>':
                o += "&gt;";
                break;
            case '"':
                o += "&quot;";
                break;
            case '\\'':
                o += "&#39;";
                break;
            default:
                o += (char)c;
        }
    }
    return o;
}""",
        required=True,
        label="UTF-8 he() 核心修复",
    )

    # 2. 让补丁说明使用 he_note()，正确换行显示多行备注
    replace_exact(
        web_cpp,
        'o << "<div class=\'patch-note\'>" << he(e.attr.note) << "</div>\\n";',
        'o << "<div class=\'patch-note\'>" << he_note(e.attr.note) << "</div>\\n";',
        required=False,
        label="Note 换行渲染",
    )

    # 3. HTML lang 与中文字体回退栈
    replace_exact(
        web_cpp,
        "<!DOCTYPE html><html lang='en'><head><meta charset=UTF-8>",
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset=UTF-8>",
        required=False,
        label="HTML lang",
    )
    replace_all_exact(
        web_cpp,
        "font-family:'Roboto',sans-serif",
        "font-family:'Roboto','PingFang SC','Noto Sans CJK SC','Microsoft YaHei',sans-serif",
        required=False,
        label="中文字体回退栈",
    )

    add_game_version_picker(web_cpp)

    # 4. WebUI 界面文案汉化
    single_replacements = [
        ('{XML_SYSTEM_PATH, "System"},', '{XML_SYSTEM_PATH, "系统"},', "系统标签"),
        ('">&#9881; Settings</a></li>\\n";', '">&#9881; 设置</a></li>\\n";', "设置导航"),
        ('o << common_head("Patch Manager - Settings");', 'o << common_head("PS 补丁管理器 - 设置");', "设置页标题"),
        ('o << "<h6 style=\'margin:16px 0 10px;color:var(--txt-dim)\'>Settings</h6>\\n";',
         'o << "<h6 style=\'margin:16px 0 10px;color:var(--txt-dim)\'>全局设置</h6>\\n";', "设置副标题"),
        ('"Stored in <code class=\'code-font\'>"', '"配置文件路径：<code class=\'code-font\'>"', "配置文件路径"),
        ('o << "<p style=\'color:var(--txt-dim)\'>No settings registered.</p>\\n";',
         'o << "<p style=\'color:var(--txt-dim)\'>暂无可配置项。</p>\\n";', "无设置提示"),
        ('o << common_head("Patch Manager");', 'o << common_head("PS 补丁管理器");', "首页标题"),
        ('placeholder=\'Search title, title ID, app version...\'',
         'placeholder=\'搜索游戏名、Title ID 或版本号...\'', "搜索框占位符"),
        ('o << "<p style=\'color:var(--txt-dim)\'>No XML files found.</p>\\n";',
         'o << "<p style=\'color:var(--txt-dim)\'>未找到 XML 补丁文件，请将补丁放入 /data/user/patches/。</p>\\n";', "无XML提示"),
        ('std::string page_title = "Patch Manager - " + tid;',
         'std::string page_title = "PS 补丁管理器 - " + tid;', "详情页标题"),
        ('o << "<p style=\'color:var(--txt-dim)\'>No patches found.</p>\\n";',
         'o << "<p style=\'color:var(--txt-dim)\'>该文件内暂无可用补丁。</p>\\n";', "无补丁提示"),
        ('o << "<details><summary>Details</summary>\\n";',
         'o << "<details><summary>补丁详情</summary>\\n";', "详情折叠栏"),
        ('o << "<th>Author</th>";', 'o << "<th>作者</th>";', "表头-作者"),
        ('o << "<th>PatchVer</th>";', 'o << "<th>补丁版本</th>";', "表头-补丁版本"),
        ('o << "<th>AppElf</th>";', 'o << "<th>目标程序</th>";', "表头-程序"),
        ('o << "<th>ImageBase</th>";', 'o << "<th>基址</th>";', "表头-基址"),
        ('<< "<th>Type</th><th>Address</th><th>Value</th>";',
         '<< "<th>类型</th><th>地址</th><th>数值</th>";', "表头-指令"),
        ('o << "<th>Offset</th>";', 'o << "<th>偏移</th>";', "表头-偏移"),
        ('o << "<th>Size</th>";', 'o << "<th>长度</th>";', "表头-长度"),
        ('o << "<th>Target</th>";', 'o << "<th>目标</th>";', "表头-目标"),
        (
            'add_setting("apply_patch_diagnostic", "Patch Diagnostic", "Enable verbose notification during patching process", SettingType::Bool, "0");',
            'add_setting("apply_patch_diagnostic", "补丁诊断通知", "应用补丁时在主机右上角显示详细调试通知", SettingType::Bool, "0");',
            "设置项-诊断通知",
        ),
        (
            'add_setting("apply_120hz_videoout", "Patch VideoOut for 120hz", "Patches libSceVideoOut for 120hz", SettingType::Bool, "0");',
            'add_setting("apply_120hz_videoout", "强制开启 120Hz 输出", "修补 libSceVideoOut 强制启用 120Hz（GTA6 40/60FPS 等高帧率补丁必需）", SettingType::Bool, "0");',
            "设置项-120Hz",
        ),
        (
            'add_setting("pop_up_browser", "Pop Up Browser", "Automatically opens the browser when injecting the payload", SettingType::Bool, "1");',
            'add_setting("pop_up_browser", "注入后自动弹出浏览器", "注入 Payload 后自动打开补丁管理网页", SettingType::Bool, "1");',
            "设置项-自动弹窗",
        ),
    ]
    for old, new, label in single_replacements:
        replace_exact(web_cpp, old, new, required=False, label=label)

    # 多处出现的通用按钮/标题
    multi_replacements = [
        ('o << "<h5 style=\'margin-bottom:8px\'>Patch Manager</h5>\\n";',
         'o << "<h5 style=\'margin-bottom:8px\'>PS 补丁管理器</h5>\\n";', "主标题"),
        ('<< (on ? "Disable" : "Enable") << "</a>\\n"',
         '<< (on ? "禁用" : "启用") << "</a>\\n"', "启用/禁用按钮"),
        ('<< "Save</button>\\n"', '<< "保存</button>\\n"', "保存按钮JS"),
        ('class=\'setting-save\'>Save</button>\\n"', 'class=\'setting-save\'>保存</button>\\n"', "保存按钮NoJS"),
        ('"(no title)"', '"(无标题)"', "无标题兜底"),
    ]
    for old, new, label in multi_replacements:
        replace_all_exact(web_cpp, old, new, required=False, label=label)

    # 5. PS5 桌面快捷方式汉化（保留 en-US 回退并写入简体中文标题）
    install_c = repo_dir / "patch-web/install.c"
    if install_c.exists():
        replace_exact(
            install_c,
            '    return install_shortcut("ILNY26228", "http://127.0.0.1:" xstr(WEB_PORT), "Patch Manager");',
            '    return install_shortcut("ILNY26228", "http://127.0.0.1:" xstr(WEB_PORT), "PS 补丁管理器");',
            required=False,
            label="PS5 快捷方式标题",
        )

    # 6. 系统通知汉化（patch-server/patch_user_xml.cpp）
    user_xml_cpp = repo_dir / "patch-server/patch_user_xml.cpp"
    if user_xml_cpp.exists():
        replace_exact(
            user_xml_cpp,
            """        notify(ELF_NAME
               ":\\n"
               "%ld %s Applied\\n"
               "%ld %s Applied",
               p.patch_applied,
               (p.patch_applied == 1) ? "Patch" : "Patches",
               p.line_applied,
               (p.line_applied == 1) ? "Patch Line" : "Patch Lines");""",
            """        notify(ELF_NAME
               ":\\n"
               "已应用 %ld 个补丁\\n"
               "共写入 %ld 条规则",
               p.patch_applied,
               p.line_applied);""",
            required=False,
            label="补丁应用成功通知",
        )

    print(f"[OK] 已成功对 {repo_dir} 应用 UTF-8 修复与中文汉化补丁")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"用法: {sys.argv[0]} <upstream-ps-patch-system-dir>", file=sys.stderr)
        sys.exit(1)
    apply_patches(Path(sys.argv[1]))
