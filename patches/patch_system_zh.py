#!/usr/bin/env python3
"""
对上游 illusionyy/ps-patch-system 源码应用 UTF-8 中文支持修复、本机游戏置顶与界面汉化（幂等）。
核心修复与增强：
  1. 移除 patch-web/main.cpp 中 he() 将所有非 ASCII 字节(>127)替换为 '?' 的逻辑；
  2. 补齐单引号转义，并为 Note 字段增加字面量 '\\n' 转 '<br>' 换行渲染；
  3. 设置页面语言为 zh-CN 并补充中文字体回退栈；
  4. 汉化 WebUI 文案、PS5 桌面快捷方式名称及系统通知提示；
  5. 增强 PS4/PS5 本机游戏与版本识别（兼容内置/外置硬盘、app.db/appinfo.db 锁兜底、param.sfo 与 PKG 明文头）；
  6. 在 PS4/PS5 列表页将本机已安装游戏置顶展示，未安装补丁默认折叠并按游戏名归并多地区 Title ID；
  7. 列表页改用轻量 XML 摘要缓存并优化 /toggle 保存路径，大幅提升 PS4 大量 XML 场景下的响应速度；
  8. 在 PS5 主机上按本机游戏的 Title ID 保存 120Hz 白名单。
"""

from pathlib import Path
from shutil import copyfile
import sys


def replace_exact(path: Path, old: str | tuple[str, ...], new: str, required: bool = True, label: str = "") -> bool:
    """精确替换单处源码锚点，支持上游多个已知版本和幂等重跑。"""
    text = path.read_text(encoding="utf-8")
    if new in text:
        return True
    anchors = (old,) if isinstance(old, str) else old
    for anchor in anchors:
        if anchor in text:
            path.write_text(text.replace(anchor, new, 1), encoding="utf-8")
            return True
    msg = f"锚点未找到 [{label or path.name}]: {path}"
    if required:
        expected = "\n--- 或 ---\n".join(anchors)
        raise RuntimeError(f"{msg}\n--- 期望匹配片段 ---\n{expected}")
    print(f"[WARN] {msg}（可选汉化项已跳过）")
    return False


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


def add_installed_games_and_version_ui(web_cpp: Path) -> None:
    """接入本机游戏批量识别、PS4/PS5 置顶归并列表、版本展开器与轻量缓存优化。"""
    header = "installed_game_version.hpp"
    copyfile(Path(__file__).with_name(header), web_cpp.with_name(header))

    # 1. 引入游戏版本与安装检测头文件
    replace_exact(
        web_cpp,
        '#include "../shared/patch-common.h"',
        f'#include "../shared/patch-common.h"\n#include "../shared/videoout_120hz.hpp"\n#include "{header}"',
        label="接入本机游戏版本头文件",
    )

    # 2. 汉化系统目录名称
    replace_exact(
        web_cpp,
        """static const std::map<std::string, std::string> g_friendly_names = {
    {XML_PS4_PATH, "PS4"},
    {XML_PS5_PATH, "PS5"},
    {XML_SYSTEM_PATH, "System"},
};""",
        """static const std::map<std::string, std::string> g_friendly_names = {
    {XML_PS4_PATH, "PS4"},
    {XML_PS5_PATH, "PS5"},
    {XML_SYSTEM_PATH, "系统"},
};""",
        label="目录标签友好名称",
    )

    # 3. 注入轻量 XML 摘要缓存与本机已安装游戏缓存辅助方法
    replace_exact(
        web_cpp,
        """    std::vector<SettingEntry> settings_registry;
    using TitleVerKey = std::pair<std::string, std::string>;""",
        r"""    std::vector<SettingEntry> settings_registry;
    using TitleVerKey = std::pair<std::string, std::string>;

    struct XmlSummary
    {
        std::string fname;
        std::string tid;
        std::string primary_title;
        std::string titles_joined;
        std::string vers_joined;
        std::vector<std::string> vers;
        std::vector<std::string> hashes;
        bool has_mask{false};
    };

    struct FolderCacheEntry
    {
        std::uint64_t signature{0};
        std::vector<XmlSummary> items;
    };

    mutable std::map<std::string, FolderCacheEntry> folder_cache;
    mutable game_version::InstalledGameMap installed_cache;
    mutable std::chrono::steady_clock::time_point installed_cache_at{};
    mutable bool installed_cache_ready{false};

    static bool is_game_folder(const std::string& dirname)
    {
        return dirname == XML_PS4_PATH || dirname == XML_PS5_PATH || dirname == "xml";
    }

#if defined(__PROSPERO__)
    fs::path videoout_120hz_dir() const
    {
        return fs::path(patches_root) / VIDEOOUT_120HZ_DIR;
    }

    bool set_videoout_120hz(const std::string& tid, bool enabled) const
    {
        const auto dir = videoout_120hz_dir();
        const auto marker = dir / tid;
        std::error_code ec;
        if (!enabled)
        {
            fs::remove(marker, ec);
            return !ec;
        }

        fs::create_directory(dir, ec);
        if (ec)
        {
            return false;
        }
        std::ofstream file(marker, std::ios::app);
        file.close();
        return file.good();
    }
#endif

    static std::string join_strings(const std::vector<std::string>& items, const char* sep = ", ")
    {
        std::string out;
        for (std::size_t i = 0; i < items.size(); ++i)
        {
            if (i > 0)
            {
                out += sep;
            }
            out += items[i];
        }
        return out;
    }

    // 轻量读取 XML 元数据与补丁 Hash，跳过 PatchList/Line 以大幅提升 PS4 大量文件场景速度
    static XmlSummary scan_xml_summary(const fs::path& path, const std::string& subdir)
    {
        XmlSummary summary;
        pugi::xml_document doc;
        if (!doc.load_file(path.string().c_str()))
        {
            return summary;
        }

        summary.fname = path.filename().string();
        summary.tid = game_version::normalize_title_id(title_id_from_filename(summary.fname));
        if (summary.tid.empty())
        {
            summary.tid = title_id_from_filename(summary.fname);
        }

        std::vector<std::string> titles;
        std::unordered_set<std::string> seen_titles;
        std::unordered_set<std::string> seen_vers;

        for (auto meta : doc.child("Patch").children("Metadata"))
        {
            PatchEntry tmpl{};
            tmpl.subdir = subdir;
            tmpl.file = summary.fname;
            tmpl.attr.title = meta.attribute("Title").as_string();
            tmpl.attr.name = meta.attribute("Name").as_string();
            tmpl.attr.appVer = meta.attribute("AppVer").as_string();
            tmpl.attr.appElf = meta.attribute("AppElf").as_string();

            if (tmpl.attr.title[0])
            {
                std::string t(tmpl.attr.title);
                if (summary.primary_title.empty())
                {
                    summary.primary_title = t;
                }
                if (seen_titles.insert(t).second)
                {
                    titles.push_back(std::move(t));
                }
            }

            auto versions = split_ver(tmpl.attr.appVer);
            if (versions.empty())
            {
                versions.push_back("");
            }
            for (const auto& ver : versions)
            {
                if (!ver.empty())
                {
                    if (ver == "mask")
                    {
                        summary.has_mask = true;
                    }
                    if (seen_vers.insert(ver).second)
                    {
                        summary.vers.push_back(ver);
                    }
                }
                PatchEntry e = tmpl;
                e.singleAppVer = ver;
                summary.hashes.push_back(patch_hash_str(e));
            }
        }

        summary.titles_joined = join_strings(titles);
        summary.vers_joined = join_strings(summary.vers);
        return summary;
    }

    // 计算目录内 XML 文件指纹（数量 + 文件名 + 大小 + 修改时间），文件变动时自动失效缓存
    static std::uint64_t compute_folder_signature(const fs::path& subdir, std::vector<fs::path>& xml_files)
    {
        xml_files.clear();
        std::uint64_t sig = 14695981039346656037ULL;
        const fs::path sp = settings_path_for(subdir);
        std::error_code ec;
        for (const auto& de : fs::directory_iterator(subdir, ec))
        {
            if (ec)
            {
                break;
            }
            if (sid(de.path().extension().c_str()) != xml_hash || de.path() == sp)
            {
                continue;
            }
            xml_files.push_back(de.path());
        }
        std::sort(xml_files.begin(), xml_files.end());

        auto mix = [&](std::uint64_t val) {
            sig ^= val;
            sig *= 1099511628211ULL;
        };
        mix(static_cast<std::uint64_t>(xml_files.size()));
        for (const auto& file : xml_files)
        {
            const auto name = file.filename().string();
            for (unsigned char ch : name)
            {
                mix(ch);
            }
            std::error_code f_ec;
            const auto sz = fs::file_size(file, f_ec);
            if (!f_ec)
            {
                mix(static_cast<std::uint64_t>(sz));
            }
            const auto mt = fs::last_write_time(file, f_ec);
            if (!f_ec)
            {
                mix(static_cast<std::uint64_t>(mt.time_since_epoch().count()));
            }
        }
        return sig;
    }

    const std::vector<XmlSummary>& get_folder_summaries(const fs::path& subdir) const
    {
        const std::string key = subdir.string();
        std::vector<fs::path> xml_files;
        const std::uint64_t sig = compute_folder_signature(subdir, xml_files);
        const auto it = folder_cache.find(key);
        if (it != folder_cache.end() && it->second.signature == sig)
        {
            return it->second.items;
        }

        const std::string dirname = subdir.filename().string();
        FolderCacheEntry entry;
        entry.signature = sig;
        entry.items.reserve(xml_files.size());
        for (const auto& file : xml_files)
        {
            XmlSummary s = scan_xml_summary(file, dirname);
            if (!s.hashes.empty())
            {
                entry.items.push_back(std::move(s));
            }
        }
        std::sort(entry.items.begin(), entry.items.end(), [](const XmlSummary& a, const XmlSummary& b) {
            return a.fname < b.fname;
        });

        auto& stored = folder_cache[key];
        stored = std::move(entry);
        return stored.items;
    }

    const game_version::InstalledGameMap& get_installed_games(bool force_refresh = false) const
    {
        const auto now = std::chrono::steady_clock::now();
        if (force_refresh || !installed_cache_ready ||
            std::chrono::duration_cast<std::chrono::seconds>(now - installed_cache_at).count() >= 30)
        {
            installed_cache = game_version::load_installed_games();
            installed_cache_at = now;
            installed_cache_ready = true;
        }
        return installed_cache;
    }

    std::size_t count_enabled_hashes(const std::vector<std::string>& hashes) const
    {
        std::size_t enabled = 0;
        for (const auto& h : hashes)
        {
            const auto it = state.find(h);
            if (it != state.end() && it->second)
            {
                ++enabled;
            }
        }
        return enabled;
    }""",
        label="注入轻量摘要与本机游戏缓存",
    )

    # 4. 隐藏旧版 xml 目录，过滤不含补丁 XML 的杂项目录，并固定标签顺序
    replace_exact(
        web_cpp,
        """    std::vector<fs::path> get_tab_dirs() const
    {
        std::vector<fs::path> dirs;
        for (auto& de : fs::directory_iterator(patches_root))
        {
            if (de.is_directory())
            {
                dirs.push_back(de.path());
            }
        }
        std::sort(dirs.begin(), dirs.end());
        return dirs;
    }""",
        """    std::vector<fs::path> get_tab_dirs() const
    {
        auto has_patch_xml = [](const fs::path& dir) -> bool {
            const fs::path sp = settings_path_for(dir);
            std::error_code ec;
            for (const auto& entry : fs::directory_iterator(dir, ec))
            {
                if (ec)
                {
                    break;
                }
                if (sid(entry.path().extension().c_str()) == xml_hash && entry.path() != sp)
                {
                    return true;
                }
            }
            return false;
        };

        auto dir_rank = [](const std::string& name) -> int {
            if (name == XML_PS4_PATH) return 0;
            if (name == XML_PS5_PATH) return 1;
            if (name == XML_SYSTEM_PATH) return 2;
            return 3;
        };

        std::vector<fs::path> dirs;
        std::error_code ec;
        for (const auto& de : fs::directory_iterator(patches_root, ec))
        {
            if (ec)
            {
                break;
            }
            if (!de.is_directory())
            {
                continue;
            }
            const std::string name = de.path().filename().string();
            if (name == "xml")
            {
                continue;
            }
            const bool is_builtin = (name == XML_PS4_PATH || name == XML_PS5_PATH || name == XML_SYSTEM_PATH);
            if (is_builtin || has_patch_xml(de.path()))
            {
                dirs.push_back(de.path());
            }
        }
        std::sort(dirs.begin(), dirs.end(), [&](const fs::path& a, const fs::path& b) {
            const std::string na = a.filename().string();
            const std::string nb = b.filename().string();
            const int ra = dir_rank(na);
            const int rb = dir_rank(nb);
            return ra != rb ? ra < rb : na < nb;
        });
        return dirs;
    }""",
        label="过滤无XML目录并固定标签顺序",
    )

    # 5. 新增列表页置顶/归并/徽章与详情页版本选择器样式
    replace_exact(
        web_cpp,
        """                      ".patch-card{background:var(--surface);border:1px solid var(--border);\"""",
        """                      ".folder-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:14px 0 12px}"
                      ".folder-toolbar .search-wrap{margin:0;flex:1;min-width:240px}"
                      ".folder-toolbar .search-wrap input{width:100%;max-width:420px;box-sizing:border-box}"
                      ".refresh-btn{display:inline-flex;align-items:center;gap:4px;padding:6px 12px;"
                      "background:var(--surface2);color:var(--accent);border:1px solid var(--border);"
                      "border-radius:4px;text-decoration:none;font-size:13px}"
                      ".refresh-btn:hover{background:var(--surface3)}"
                      ".folder-stats{color:var(--txt-dim);font-size:12px}"
                      ".group-banner{display:flex;align-items:center;justify-content:space-between;"
                      "background:var(--surface2);border-left:4px solid var(--accent);"
                      "padding:7px 12px;margin:12px 0 6px;font-weight:500;color:var(--txt)}"
                      ".group-banner.installed{border-left-color:#66bb6a}"
                      ".group-banner.enabled{border-left-color:#ab47bc}"
                      ".file-row.installed-row{background:rgba(102,187,106,0.06)}"
                      ".file-row.installed-row:hover{background:rgba(102,187,106,0.12)}"
                      ".file-main{flex:1;min-width:0}"
                      ".file-title{color:var(--txt);font-weight:500;margin-right:8px}"
                      ".videoout-choice{flex-shrink:0;white-space:nowrap;color:var(--txt-dim)}"
                      ".videoout-choice>span{color:inherit}"
                      "#videoout-status{color:#ef9a9a}"
                      ".badge-row{display:inline-flex;flex-wrap:wrap;gap:6px;margin-top:4px;vertical-align:middle}"
                      ".badge-tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;line-height:18px}"
                      ".badge-ver{background:#1b3b24;color:#81c784;border:1px solid #2e5d3b}"
                      ".badge-match{background:#163a26;color:#69f0ae;border:1px solid #2e7d32}"
                      ".badge-mask{background:#162d42;color:#64b5f6;border:1px solid #1e4d73}"
                      ".badge-mismatch{background:#3d2b14;color:#ffb74d;border:1px solid #7a521f}"
                      ".badge-enabled{background:#321b3d;color:#ce93d8;border:1px solid #6a1b9a}"
                      ".badge-dim{background:var(--surface2);color:var(--txt-dim);border:1px solid var(--border)}"
                      ".uninstalled-group{margin-top:16px;border:1px solid var(--border);border-radius:6px;background:var(--surface)}"
                      ".uninstalled-group>summary{padding:10px 14px;margin:0;background:var(--surface2);"
                      "color:var(--txt);font-size:14px;font-weight:500;border-radius:6px;cursor:pointer}"
                      ".uninstalled-group[open]>summary{border-bottom:1px solid var(--border);border-radius:6px 6px 0 0}"
                      ".merged-row{padding:9px 12px;border-bottom:1px solid var(--border2)}"
                      ".merged-row:hover{background:var(--surface2)}"
                      ".merged-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px;margin-bottom:6px}"
                      ".merged-title{color:var(--txt);font-weight:500}"
                      ".merged-vers{color:var(--txt-dim);font-size:12px}"
                      ".tid-pills{display:flex;flex-wrap:wrap;gap:6px}"
                      ".tid-pill{display:inline-block;padding:2px 8px;border-radius:4px;background:var(--surface3);"
                      "color:var(--accent);font-family:'Roboto Mono',monospace;font-size:12px;text-decoration:none;"
                      "border:1px solid transparent}"
                      ".tid-pill:hover{border-color:var(--accent);text-decoration:none;background:#2e3d45}"
                      ".tid-pill.has-enabled{border-color:#ab47bc;color:#e1bee7}"
                      ".version-picker{margin-bottom:14px;color:var(--txt-dim)}"
                      ".version-picker form{display:flex;align-items:center;flex-wrap:wrap;gap:8px}"
                      ".version-picker select.browser-default{width:auto;height:32px;color:var(--txt);"
                      "background:var(--surface2);border:1px solid var(--border)}"
                      ".patch-version>summary.section-header{font-size:14px;color:var(--txt)}"
                      ".patch-card{background:var(--surface);border:1px solid var(--border);\"""",
        label="新增置顶归并与版本分组样式",
    )

    # 6. 重写 build_folder_page：本机已安装置顶 + 未安装区默认折叠并按游戏名归并多地区 CUSA
    replace_exact(
        web_cpp,
        r"""    std::string build_folder_page(const fs::path& subdir,
                                  const std::vector<fs::path>& all_dirs) const
    {
        std::string dirname = subdir.filename().string();

        struct RowInfo
        {
            std::string fname, route, titles, tid, appVers;
        };
        std::vector<RowInfo> rows;

        for (auto& de : fs::directory_iterator(subdir))
        {
            if (sid(de.path().extension().c_str()) != xml_hash)
            {
                continue;
            }
            if (de.path() == settings_path_for(subdir))
            {
                continue;
            }

            ParsedFile pf = parse_xml(de.path(), dirname);
            if (pf.entries.empty())
            {
                continue;
            }

            std::string fname = de.path().filename().string();
            std::string tid = title_id_from_filename(fname);

            std::vector<std::string> titles, vers;
            std::map<std::string, bool> seen_title, seen_ver;

            for (const auto& e : pf.entries)
            {
                if (e.attr.title[0] && !seen_title[e.attr.title])
                {
                    titles.push_back(e.attr.title);
                    seen_title[e.attr.title] = true;
                }
                if (!e.singleAppVer.empty() && !seen_ver[e.singleAppVer])
                {
                    vers.push_back(e.singleAppVer);
                    seen_ver[e.singleAppVer] = true;
                }
            }

            auto join = [](const std::vector<std::string>& v)
            {
                std::string s;
                for (size_t i = 0; i < v.size(); i++)
                {
                    if (i)
                    {
                        s += ", ";
                    }
                    s += v[i];
                }
                return s;
            };
            rows.push_back({fname, fname, join(titles), tid, join(vers)});
        }

        std::sort(rows.begin(), rows.end(), [](const RowInfo& a, const RowInfo& b)
                  { return a.fname < b.fname; });

        std::ostringstream o;
        o << common_head("Patch Manager");
        o << "<h5 style='margin-bottom:8px'>Patch Manager</h5>\n";
        o << build_tab_nav(all_dirs, dirname);

        o << "<div class='search-wrap js-only' style='display:none'>"
             "<input type='text' id='search' placeholder='Search title, title ID, app version...'"
             " oninput=\"filterRows(this.value)\">"
             "</div>\n";

        if (rows.empty())
        {
            o << "<p style='color:var(--txt-dim)'>No XML files found.</p>\n";
        }
        else
        {
            o << "<div id='file-list'>\n";
            for (const auto& r : rows)
            {
                o << "<div class='file-row' data-search='"
                  << he(r.titles) << " " << he(r.tid) << " " << he(r.appVers) << "'>\n"
                  << "<a href='/" << he(dirname) << "/" << r.route << "'>" << he(r.tid) << "</a>\n"
                  << "<span class='file-meta'>"
                  << he(r.titles.empty() ? "(no title)" : r.titles)
                  << " &nbsp;|&nbsp; "
                  << he(r.appVers.empty() ? "-" : r.appVers)
                  << "</span>\n</div>\n";
            }
            o << "</div>\n";
        }

        o << "<script>\n"
             "function filterRows(q){\n"
             "  q=q.trim().toLowerCase();\n"
             "  document.querySelectorAll('#file-list .file-row').forEach(function(r){\n"
             "    var s=(r.dataset.search||'').toLowerCase();\n"
             "    r.classList.toggle('hidden',q.length>0&&s.indexOf(q)===-1);\n"
             "  });\n"
             "}\n"
             "</script>\n";

        o << common_foot();
        return o.str();
    }""",
        r"""    std::string build_folder_page(const fs::path& subdir,
                                  const std::vector<fs::path>& all_dirs,
                                  bool force_refresh = false) const
    {
        const std::string dirname = subdir.filename().string();
        const auto& summaries = get_folder_summaries(subdir);
        const bool game_tab = is_game_folder(dirname);
        const game_version::InstalledGameMap empty_installed;
        const auto& installed_games = game_tab ? get_installed_games(force_refresh) : empty_installed;

        struct FlatRow
        {
            const XmlSummary* summary{nullptr};
            std::string installed_ver;
            bool is_installed{false};
            bool version_matched{false};
            std::size_t enabled_count{0};
        };

        struct MergedGroup
        {
            std::string title;
            std::vector<const XmlSummary*> items;
            std::vector<std::string> vers;
            std::unordered_set<std::string> seen_vers;
        };

        std::vector<FlatRow> installed_rows;
        std::vector<FlatRow> enabled_other_rows;
        std::vector<const XmlSummary*> uninstalled_items;

#if defined(__PROSPERO__)
        std::unordered_set<std::string> listed_games;
#endif
        for (const auto& s : summaries)
        {
            const std::size_t en_cnt = count_enabled_hashes(s.hashes);
            if (!game_tab)
            {
                installed_rows.push_back({&s, {}, false, false, en_cnt});
                continue;
            }
            const auto it = installed_games.find(s.tid);
            if (it != installed_games.end() && it->second.installed)
            {
                const std::string& ver = it->second.version;
                const bool exact_match = !ver.empty() &&
                                         std::find(s.vers.begin(), s.vers.end(), ver) != s.vers.end();
                installed_rows.push_back({&s, ver, true, exact_match, en_cnt});
#if defined(__PROSPERO__)
                listed_games.insert(s.tid);
#endif
            }
            else if (en_cnt > 0)
            {
                enabled_other_rows.push_back({&s, {}, false, false, en_cnt});
            }
            else
            {
                uninstalled_items.push_back(&s);
            }
        }

#if defined(__PROSPERO__)
        std::vector<XmlSummary> installed_without_xml;
        if (dirname == XML_PS4_PATH || dirname == XML_PS5_PATH)
        {
            installed_without_xml.reserve(installed_games.size());
            for (const auto& [tid, game] : installed_games)
            {
                const bool same_platform = dirname == XML_PS5_PATH
                                                ? game_version::is_ps5_title_id(tid)
                                                : game_version::is_ps4_title_id(tid);
                if (game.installed && same_platform && listed_games.find(tid) == listed_games.end())
                {
                    auto& summary = installed_without_xml.emplace_back();
                    summary.tid = tid;
                    summary.titles_joined = "无补丁 XML";
                    installed_rows.push_back({&summary, game.version, true, false, 0});
                }
            }
        }
#endif

        // 本机已安装游戏优先展示已启用补丁的条目，其次按标题与 Title ID 排序
        std::sort(installed_rows.begin(), installed_rows.end(), [](const FlatRow& a, const FlatRow& b) {
            if ((a.enabled_count > 0) != (b.enabled_count > 0))
            {
                return a.enabled_count > b.enabled_count;
            }
            if (a.summary->primary_title != b.summary->primary_title)
            {
                return a.summary->primary_title < b.summary->primary_title;
            }
            return a.summary->tid < b.summary->tid;
        });

        // 未安装列表按主游戏名归并多地区 CUSA/PPSA，显著减少长列表行数
        std::vector<MergedGroup> merged_groups;
        std::unordered_map<std::string, std::size_t> group_index;
        for (const auto* s : uninstalled_items)
        {
            const std::string key = s->primary_title.empty() ? s->tid : s->primary_title;
            auto it = group_index.find(key);
            if (it == group_index.end())
            {
                const std::size_t idx = merged_groups.size();
                group_index[key] = idx;
                merged_groups.push_back({key, {}, {}, {}});
                it = group_index.find(key);
            }
            auto& grp = merged_groups[it->second];
            grp.items.push_back(s);
            for (const auto& v : s->vers)
            {
                if (grp.seen_vers.insert(v).second)
                {
                    grp.vers.push_back(v);
                }
            }
        }
        std::sort(merged_groups.begin(), merged_groups.end(), [](const MergedGroup& a, const MergedGroup& b) {
            return a.title < b.title;
        });

        auto render_flat_row = [&](std::ostringstream& out, const FlatRow& r) {
            const auto& s = *r.summary;
            out << "<div class='file-row filter-item" << (r.is_installed ? " installed-row" : "") << "' data-search='"
                << he(s.titles_joined) << " " << he(s.tid) << " " << he(s.vers_joined)
                << (r.installed_ver.empty() ? "" : " " + he(r.installed_ver)) << "'>\n";
            if (s.fname.empty())
            {
                out << "<code>" << he(s.tid) << "</code>\n";
            }
            else
            {
                out << "<a href='/" << he(dirname) << "/" << he(s.fname) << "'>" << he(s.tid) << "</a>\n";
            }
            out << "<div class='file-main'>"
                << "<span class='file-title'>"
                << he(s.titles_joined.empty() ? "(无标题)" : s.titles_joined) << "</span>";

            out << "<span class='badge-row'>";
            if (r.is_installed)
            {
                if (!r.installed_ver.empty())
                {
                    out << "<span class='badge-tag badge-ver'>本机 v" << he(r.installed_ver) << "</span>";
                    if (r.version_matched)
                    {
                        out << "<span class='badge-tag badge-match'>版本匹配</span>";
                    }
                    else if (s.has_mask)
                    {
                        out << "<span class='badge-tag badge-mask'>通用匹配</span>";
                    }
                    else if (!s.fname.empty())
                    {
                        out << "<span class='badge-tag badge-mismatch'>无对应版本</span>";
                    }
                }
                else
                {
                    out << "<span class='badge-tag badge-dim'>已安装 · 版本未知</span>";
                    if (s.has_mask)
                    {
                        out << "<span class='badge-tag badge-mask'>通用匹配</span>";
                    }
                }
            }
            if (r.enabled_count > 0)
            {
                out << "<span class='badge-tag badge-enabled'>已启用 " << r.enabled_count << " 项</span>";
            }
            out << "</span>";

            if (!s.fname.empty())
            {
                out << "<div class='file-meta'>支持版本：" << he(s.vers_joined.empty() ? "-" : s.vers_joined) << "</div>";
            }
            out << "</div>\n";
#if defined(__PROSPERO__)
            if (r.is_installed && game_version::is_game_title_id(s.tid))
            {
                std::error_code ec;
                const bool on = fs::is_regular_file(videoout_120hz_dir() / s.tid, ec);
                out << "<label class='videoout-choice'>"
                    << "<input type='checkbox' class='filled-in' data-title-id='" << he(s.tid)
                    << "' onchange='saveVideoout120Hz(this)'" << (on ? " checked" : "") << ">"
                    << "<span>强制 120Hz</span></label>\n";
            }
#endif
            out << "</div>\n";
        };

        std::ostringstream o;
        o << common_head("PS 补丁管理器");
        o << "<h5 style='margin-bottom:8px'>PS 补丁管理器</h5>\n";
        o << build_tab_nav(all_dirs, dirname);

        o << "<div class='folder-toolbar'>\n"
             "<div class='search-wrap js-only' style='display:none'>"
             "<input type='text' id='search' placeholder='搜索游戏名、Title ID 或版本号...'"
             " oninput=\"filterRows(this.value)\">"
             "</div>\n";
        if (game_tab)
        {
            o << "<a class='refresh-btn' href='/" << he(dirname) << "?refresh=1'>&#8635; 刷新本机游戏</a>\n"
              << "<span class='folder-stats'>本机游戏 " << installed_rows.size()
              << " 款 · 补丁库共 " << summaries.size() << " 个 XML</span>\n";
        }
        else
        {
            o << "<span class='folder-stats'>共 " << summaries.size() << " 个 XML</span>\n";
        }
        o << "</div>\n";

#if defined(__PROSPERO__)
        if (!installed_rows.empty() && game_tab)
        {
            o << "<p id='videoout-status' role='status' hidden></p>\n";
        }
#endif

        if (summaries.empty() && installed_rows.empty())
        {
            o << "<p style='color:var(--txt-dim)'>未找到 XML 补丁文件，请将补丁放入 /data/user/patches/。</p>\n";
        }
        else if (!game_tab)
        {
            o << "<div id='file-list'>\n";
            for (const auto& r : installed_rows)
            {
                render_flat_row(o, r);
            }
            o << "</div>\n";
        }
        else
        {
            o << "<div id='file-list'>\n";
            if (!installed_rows.empty())
            {
                o << "<div class='group-banner installed'><span>本机已安装游戏（"
                  << installed_rows.size() << "）</span><span style='font-size:12px;color:var(--txt-dim)'>已自动置顶</span></div>\n";
                for (const auto& r : installed_rows)
                {
                    render_flat_row(o, r);
                }
            }
            else
            {
                o << "<p style='color:var(--txt-dim);margin:8px 0 12px'>未在本机检测到与当前目录匹配的已安装游戏，已直接展开全部补丁库。</p>\n";
            }

            if (!enabled_other_rows.empty())
            {
                o << "<div class='group-banner enabled'><span>已启用补丁（未检测到本机安装，"
                  << enabled_other_rows.size() << "）</span></div>\n";
                for (const auto& r : enabled_other_rows)
                {
                    render_flat_row(o, r);
                }
            }

            if (!merged_groups.empty())
            {
                const bool default_open = installed_rows.empty() && enabled_other_rows.empty();
                o << "<details id='uninstalled-group' class='uninstalled-group' data-default-open='"
                  << (default_open ? "1" : "0") << "'" << (default_open ? " open" : "") << ">\n"
                  << "<summary>未安装 / 其他全部补丁（" << merged_groups.size()
                  << " 款游戏，共 " << uninstalled_items.size() << " 个文件，点击展开）</summary>\n"
                  << "<div class='uninstalled-list'>\n";
                for (const auto& grp : merged_groups)
                {
                    std::string tids_search;
                    for (const auto* item : grp.items)
                    {
                        tids_search += ' ';
                        tids_search += item->tid;
                    }
                    const std::string vers_text = join_strings(grp.vers);
                    o << "<div class='merged-row filter-item' data-search='"
                      << he(grp.title) << he(tids_search) << " " << he(vers_text) << "'>\n"
                      << "<div class='merged-head'>"
                      << "<span class='merged-title'>" << he(grp.title) << "</span>"
                      << "<span class='merged-vers'>版本：" << he(vers_text.empty() ? "-" : vers_text) << "</span>"
                      << "</div>\n<div class='tid-pills'>\n";
                    for (const auto* item : grp.items)
                    {
                        const std::size_t en = count_enabled_hashes(item->hashes);
                        o << "<a class='tid-pill" << (en > 0 ? " has-enabled" : "") << "' href='/"
                          << he(dirname) << "/" << he(item->fname) << "'>" << he(item->tid) << "</a>\n";
                    }
                    o << "</div>\n</div>\n";
                }
                o << "</div>\n</details>\n";
            }
            o << "</div>\n";
        }

        o << "<script>\n"
             "function filterRows(q){\n"
             "  q=q.trim().toLowerCase();\n"
             "  var ug=document.getElementById('uninstalled-group');\n"
             "  var ugMatched=0;\n"
             "  document.querySelectorAll('#file-list .filter-item').forEach(function(r){\n"
             "    var s=(r.dataset.search||'').toLowerCase();\n"
             "    var hide=(q.length>0&&s.indexOf(q)===-1);\n"
             "    r.classList.toggle('hidden',hide);\n"
             "    if(!hide&&ug&&ug.contains(r)){ugMatched++;}\n"
             "  });\n"
             "  if(ug){\n"
             "    if(q.length>0){ug.open=(ugMatched>0);}\n"
             "    else{ug.open=(ug.getAttribute('data-default-open')==='1');}\n"
             "  }\n"
             "}\n"
             "</script>\n";

#if defined(__PROSPERO__)
        o << "<script>\n"
             "function saveVideoout120Hz(input){\n"
             "  var checked=input.checked;\n"
             "  var status=document.getElementById('videoout-status');\n"
             "  input.disabled=true;\n"
             "  status.hidden=true;\n"
             "  fetch('/set_120hz?title_id='+encodeURIComponent(input.dataset.titleId)+'&enabled='+(checked?'1':'0'),"
             "        {method:'POST'})\n"
             "    .then(function(response){if(!response.ok) throw new Error('save failed');})\n"
             "    .catch(function(){\n"
             "      input.checked=!checked;\n"
             "      status.textContent='保存 120Hz 设置失败，请重试。';\n"
             "      status.hidden=false;\n"
             "    })\n"
             "    .then(function(){input.disabled=false;});\n"
             "}\n"
             "</script>\n";
#endif

        o << common_foot();
        return o.str();
    }""",
        label="列表页本机置顶与未安装归并折叠",
    )

    # 7. 列表页路由支持 ?refresh=1 强制重扫本机已安装游戏
    replace_exact(
        web_cpp,
        '''                    else if (seg2.empty())
                    {
                        std::lock_guard<std::mutex> lock(mtx);
                        resp = http_resp(200, "text/html; charset=utf-8", build_folder_page(subdir, dirs));
                    }''',
        '''                    else if (seg2.empty())
                    {
                        const auto params = parse_qs(qs);
                        const auto ref_it = params.find("refresh");
                        const bool force_refresh = (ref_it != params.end() && ref_it->second == "1");
                        std::lock_guard<std::mutex> lock(mtx);
                        resp = http_resp(200, "text/html; charset=utf-8", build_folder_page(subdir, dirs, force_refresh));
                    }''',
        label="列表页支持刷新本机游戏参数",
    )

    # 8. 优化 /toggle：复用轻量摘要缓存且优先只重写受影响目录的 !_settings.xml
    replace_exact(
        web_cpp,
        """                        for (auto& de : fs::directory_iterator(patches_root))
                        {
                            if (!de.is_directory())
                            {
                                continue;
                            }
                            std::string dirname = de.path().filename().string();
                            std::vector<std::string> hashes;
                            for (auto& xe : fs::directory_iterator(de.path()))
                            {
                                if (sid(xe.path().extension().c_str()) != xml_hash)
                                {
                                    continue;
                                }
                                if (xe.path() == settings_path_for(de.path()))
                                {
                                    continue;
                                }
                                ParsedFile pf = parse_xml(xe.path(), dirname);
                                for (auto& e : pf.entries)
                                {
                                    hashes.push_back(e.hash);
                                }
                            }
                            save_settings_for(de.path(), hashes);
                        }""",
        """                        std::vector<std::pair<fs::path, std::vector<std::string>>> folder_hashes;
                        bool saved_targeted = false;
                        std::error_code dir_ec;
                        for (const auto& de : fs::directory_iterator(patches_root, dir_ec))
                        {
                            if (dir_ec)
                            {
                                break;
                            }
                            if (!de.is_directory())
                            {
                                continue;
                            }
                            const auto& summaries = get_folder_summaries(de.path());
                            if (summaries.empty())
                            {
                                continue;
                            }
                            std::vector<std::string> hashes;
                            bool contains_target = false;
                            for (const auto& s : summaries)
                            {
                                for (const auto& h : s.hashes)
                                {
                                    if (h == hi->second)
                                    {
                                        contains_target = true;
                                    }
                                    hashes.push_back(h);
                                }
                            }
                            if (contains_target)
                            {
                                save_settings_for(de.path(), hashes);
                                saved_targeted = true;
                            }
                            else
                            {
                                folder_hashes.emplace_back(de.path(), std::move(hashes));
                            }
                        }
                        if (!saved_targeted)
                        {
                            for (const auto& item : folder_hashes)
                            {
                                save_settings_for(item.first, item.second);
                            }
                        }""",
        label="优化开关保存性能",
    )

    # 9. 详情页版本参数与安装状态精确提示（区分未安装 / 已安装版本未知 / 已安装具体版本）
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
        bool has_mask_group = false;
        for (const auto& key : order)
        {
            if (key.second == "mask")
            {
                has_mask_group = true;
            }
            if (game_version::is_numeric_version(key.second) &&
                std::find(versions.begin(), versions.end(), key.second) == versions.end())
            {
                versions.push_back(key.second);
            }
        }
        const bool is_game_tid = game_version::is_game_title_id(game_version::normalize_title_id(tid));
        const auto game_info = is_game_tid ? game_version::lookup_installed_game(tid) : game_version::InstalledGame{};
        if (is_game_tid && installed_cache_ready)
        {
            const std::string norm_tid = game_version::normalize_title_id(tid);
            if (game_info.installed)
            {
                installed_cache[norm_tid] = game_info;
            }
            else
            {
                installed_cache.erase(norm_tid);
            }
        }
        const std::string& installed = game_info.version;
        const bool manual = std::find(versions.begin(), versions.end(), requested_version) != versions.end();
        const auto& selected_version = manual ? requested_version : installed;
        const bool selected_in_list = !selected_version.empty() &&
                                      std::find(versions.begin(), versions.end(), selected_version) != versions.end();

        if (is_game_tid || !versions.empty())
        {
            o << "<div class='version-picker'>";
            if (is_game_tid)
            {
                o << "<p>";
                if (!game_info.installed)
                {
                    o << "本机状态：<span class='badge-tag badge-dim'>未安装该 Title ID</span>";
                }
                else if (installed.empty())
                {
                    o << "本机状态：<span class='badge-tag badge-dim'>已安装（未读取到版本号）</span>";
                }
                else
                {
                    o << "本机版本：<span class='badge-tag badge-ver'>" << he(installed) << "</span>";
                    if (!versions.empty() && std::find(versions.begin(), versions.end(), installed) == versions.end())
                    {
                        o << (has_mask_group ? "（无精确版本补丁，可使用下方模式匹配补丁）" : "（列表中无对应版本）");
                    }
                }
                o << "</p>";
            }
            if (!versions.empty())
            {
                o << "<form method='get'><label for='view-version'>查看补丁版本</label>"
                     "<select class='browser-default' name='view_version' id='view-version'>"
                     "<option value=''>自动识别</option>";
                for (const auto& version : versions)
                {
                    o << "<option value='" << he(version) << "'" << (manual && version == requested_version ? " selected" : "")
                      << ">" << he(version) << "</option>";
                }
                o << "</select><button type='submit' class='btn-small'>查看</button></form>";
            }
            o << "</div>\n";
        }
        if (selected_in_list || (game_info.installed && has_mask_group && !manual))
        {
            std::stable_partition(order.begin(), order.end(), [&](const auto& key) {
                if (selected_in_list && key.second == selected_version)
                {
                    return true;
                }
                if (!manual && game_info.installed && key.second == "mask")
                {
                    return true;
                }
                return false;
            });
        }

        for (const auto& key : order)
        {
            const std::string& title = key.first;
            const std::string& appVer = key.second;
            const auto& patches = groups.at(key);
            const bool expanded = versions.empty() ||
                                  (selected_in_list && appVer == selected_version) ||
                                  (!manual && game_info.installed && appVer == "mask");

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


def add_videoout_allowlist(repo_dir: Path, web_cpp: Path) -> None:
    """将全局 120Hz 设置替换为 PS5 本机游戏白名单。"""
    header = "videoout_120hz.hpp"
    copyfile(Path(__file__).with_name(header), repo_dir / "shared" / header)

    replace_exact(
        web_cpp,
        '        add_setting("apply_120hz_videoout", "Patch VideoOut for 120hz", "Patches libSceVideoOut for 120hz", SettingType::Bool, "0");',
        "        // 120Hz is configured per installed game.",
        label="移除全局 120Hz 开关",
    )
    replace_exact(
        web_cpp,
        '''                             : code == 204 ? "No Content"
                             : code == 302 ? "Found"
                             : code == 503 ? "Service Unavailable"''',
        '''                             : code == 204 ? "No Content"
                             : code == 302 ? "Found"
                             : code == 400 ? "Bad Request"
                             : code == 405 ? "Method Not Allowed"
                             : code == 500 ? "Internal Server Error"
                             : code == 503 ? "Service Unavailable"''',
        label="120Hz 保存结果的 HTTP 状态",
    )
    replace_exact(
        web_cpp,
        '                case sid("/set_setting"):',
        r"""#if defined(__PROSPERO__)
                case sid("/set_120hz"):
                {
                    const auto params = parse_qs(qs);
                    const auto tid = params.find("title_id");
                    const auto enabled = params.find("enabled");
                    if (method != "POST")
                    {
                        resp = http_resp(405, "text/plain", "");
                    }
                    else if (tid == params.end() || !game_version::is_game_title_id(tid->second) ||
                             enabled == params.end() || (enabled->second != "0" && enabled->second != "1"))
                    {
                        resp = http_resp(400, "text/plain", "");
                    }
                    else
                    {
                        std::lock_guard<std::mutex> lock(mtx);
                        const bool on = enabled->second == "1";
                        const auto& games = get_installed_games(false);
                        const auto game = games.find(tid->second);
                        if (on && (game == games.end() || !game->second.installed))
                        {
                            resp = http_resp(400, "text/plain", "");
                        }
                        else
                        {
                            const bool saved = set_videoout_120hz(tid->second, on);
                            resp = http_resp(saved ? 204 : 500, "text/plain", "");
                        }
                    }
                    write(cli, resp.c_str(), resp.size());
                    close(cli);
                    return;
                }
#endif
                case sid("/set_setting"):""",
        label="本机游戏 120Hz 保存接口",
    )

    shellcore = repo_dir / "host/shellcode/shellcore_attribute.cpp"
    replace_exact(
        shellcore,
        '#include "../../shared/path.h"',
        '#include "../../shared/path.h"\n#include "../../shared/videoout_120hz.hpp"',
        label="高刷新率能力读取白名单",
    )
    replace_exact(
        shellcore,
        """static void enableHFR(const char* title_id, ATTRIBUTE3& a3)
{""",
        """static void enableHFR(const char* title_id, ATTRIBUTE3& a3)
{
    if (!videoout_120hz_enabled(title_id))
    {
        return;
    }
""",
        label="对白名单内游戏启用高刷新率能力",
    )

    server = repo_dir / "patch-server/server_patch.cpp"
    replace_exact(
        server,
        """static void do_120hz_patch(const pid_t pid, dynlib_list& info_list, patch_120hz::patch_120hz_context& hfr)
{
    const bool enabled = apply_120hz_enabled();
    if (!g_patch_registry.m_hfr_patched && enabled)""",
        """static void do_120hz_patch(const pid_t pid, dynlib_list& info_list,
                           patch_120hz::patch_120hz_context& hfr, bool requested)
{
    if (requested)""",
        label="按当前游戏决定是否强制 120Hz",
    )
    replace_exact(
        server,
        """    }
    if (!enabled)
    {
        // mark patched for this pid
        g_patch_registry.m_hfr_patched = true;
    }
}
#endif

static void run_prx_load_patch(const client_data& read_client, const uint32_t id_h)""",
        """    }
}
#endif

static void run_prx_load_patch(const client_data& read_client, const char* title_id)""",
        label="使用完整 Title ID 判断是否强制开启 120Hz",
    )
    replace_exact(
        server,
        """        if (hfr.ucc.isUCC_TitleID && hfr.m_vo_handle && hfr.m_vdec2_handle)
        {
            hfr.run_120hz_videoout_patch();
            g_patch_registry.m_hfr_patched = true;
        }
        else if (!hfr.ucc.isUCC_TitleID && hfr.m_videoout)
        {
            hfr.run_120hz_videoout_patch();
            g_patch_registry.m_hfr_patched = true;
        }""",
        """        const bool ready = hfr.ucc.isUCC_TitleID
                               ? hfr.m_vo_handle && hfr.m_vdec2_handle
                               : hfr.m_videoout != nullptr;
        if (ready && g_patch_registry.take_hfr_request(pid))
        {
            hfr.run_120hz_videoout_patch();
        }""",
        label="按进程记录已应用的 120Hz 设置",
    )
    replace_exact(
        server,
        "        hfr.ucc.isUCC_TitleID = hfr.isUCC(id_h);",
        """        hfr.ucc.isUCC_TitleID = hfr.isUCC(sid(title_id));
        const bool requested = g_patch_registry.hfr_requested(read_client.clientPid, title_id);
#else
        (void)title_id;""",
        label="进程启动时读取并记住 120Hz 配置",
    )
    replace_exact(
        server,
        "                        do_120hz_patch(read_client.clientPid, info_list, hfr);",
        "                        do_120hz_patch(read_client.clientPid, info_list, hfr, requested);",
        label="非白名单游戏跳过强制 120Hz",
    )
    replace_exact(
        server,
        """        const auto id_hash = sid(appinfo.title_id);
        run_prx_load_patch(read_client, id_hash);""",
        "        run_prx_load_patch(read_client, appinfo.title_id);",
        label="模块事件传递游戏 Title ID",
    )
    replace_exact(
        server,
        "                run_prx_load_patch(read_client, id_hash);",
        "                run_prx_load_patch(read_client, appinfo.title_id);",
        label="游戏启动传递 Title ID",
    )

    registry = repo_dir / "patch-server/patch_reg.hpp"
    replace_exact(
        registry,
        "    bool m_hfr_patched = false;",
        """    std::unordered_map<pid_t, bool> hfr_pending;
    bool hfr_requested(pid_t pid, const char* title_id);
    bool take_hfr_request(pid_t pid);""",
        label="区分同时运行的游戏进程",
    )
    registry_cpp = registry.with_suffix(".cpp")
    replace_exact(
        registry_cpp,
        '#include "patch_reg.hpp"',
        '#include "patch_reg.hpp"\n#include "../shared/videoout_120hz.hpp"',
        label="VideoOut 读取白名单",
    )
    replace_exact(
        registry_cpp,
        "bool PatchRegistry::clear_if_exists(const pid_t pid)",
        """#if defined(__PROSPERO__)
bool PatchRegistry::hfr_requested(pid_t pid, const char* title_id)
{
    std::lock_guard<std::mutex> lock(mtx);
    auto [request, first_check] = hfr_pending.try_emplace(pid, false);
    if (first_check)
    {
        patched.try_emplace(pid);
        request->second = videoout_120hz_enabled(title_id);
    }
    return request->second;
}

bool PatchRegistry::take_hfr_request(pid_t pid)
{
    std::lock_guard<std::mutex> lock(mtx);
    const auto request = hfr_pending.find(pid);
    if (request == hfr_pending.end() || !request->second)
    {
        return false;
    }
    request->second = false;
    return true;
}
#endif

bool PatchRegistry::clear_if_exists(const pid_t pid)""",
        label="同步保存启动决定并避免重复应用 120Hz",
    )
    replace_exact(
        registry_cpp,
        """            it = patched.erase(it);
#if defined(__PROSPERO__)
            m_hfr_patched = false;
#endif""",
        """#if defined(__PROSPERO__)
            hfr_pending.erase(it->first);
#endif
            it = patched.erase(it);""",
        label="随已退出游戏清理 120Hz 状态",
    )
    replace_exact(
        registry_cpp,
        """    remove_stale_pids();
    auto it = patched.find(pid);""",
        """    remove_stale_pids();
#if defined(__PROSPERO__)
    hfr_pending.erase(pid);
#endif
    auto it = patched.find(pid);""",
        label="随进程重新登记清理 120Hz 状态",
    )
    replace_exact(
        repo_dir / "patch-server/patch_web_xml.hpp",
        "bool apply_patch_diagnostic_enabled();\nbool apply_120hz_enabled();\nbool pop_up_browser_enabled();",
        "bool apply_patch_diagnostic_enabled();\nbool pop_up_browser_enabled();",
        label="移除旧 120Hz 设置声明",
    )
    replace_exact(
        repo_dir / "patch-server/patch_web_xml.cpp",
        """bool apply_patch_diagnostic_enabled()
{
    return get_root_settings_bool("apply_patch_diagnostic");
}

bool apply_120hz_enabled()
{
    return get_root_settings_bool("apply_120hz_videoout");
}

bool pop_up_browser_enabled()""",
        """bool apply_patch_diagnostic_enabled()
{
    return get_root_settings_bool("apply_patch_diagnostic");
}

bool pop_up_browser_enabled()""",
        label="移除旧 120Hz 设置读取",
    )


def harden_shellcore_codegen(repo_dir: Path) -> None:
    """Shellcode is relocated into a code cave that is not necessarily 16-byte aligned.

    The upstream assembly filter discards alignment directives. An aligned SSE
    load of a compiler-generated constant can therefore fault inside ShellCore.
    Compile only the injected ShellCore translation unit without SSE, and fail
    the build if vector registers nevertheless appear in the generated assembly.
    """
    build_script = repo_dir / "host/shellcode_build.sh"
    replace_exact(
        build_script,
        'compile_asm $PS4_PAYLOAD_SDK/bin/orbis-clang++ shellcode/shellcore.cpp _ps4 -O2',
        '''# The injected cave and its constants are not guaranteed to be 16-byte aligned.
# shellcode_gen strips .p2align, so aligned SIMD loads can SIGBUS in ShellCore.
(
    # compile_asm pipes the compiler output into awk.
    set -eo pipefail
    compile_asm $PS4_PAYLOAD_SDK/bin/orbis-clang++ shellcode/shellcore.cpp _ps4 "-O2 -mno-sse -mno-sse2"
    if [[ ! -s shellcore_ps4.txt ]]; then
        echo "ERROR: ShellCore assembly is missing or empty" >&2
        exit 1
    fi
    if grep -Ein '(^|[^[:alnum:]_])([xyz]mm[0-9]+)([^[:alnum:]_]|$)' shellcore_ps4.txt; then
        echo "ERROR: ShellCore shellcode contains SIMD registers; refusing unsafe build" >&2
        exit 1
    elif [[ $? -ne 1 ]]; then
        exit 1
    fi
)''',
        label="禁止未对齐 ShellCore 常量的 SIMD 访问",
    )


def optimize_elf_startup(repo_dir: Path) -> None:
    """Start the bundle before refreshing its backup and record monotonic timings."""
    assets = Path(__file__).parent
    copyfile(assets / "elf_backup.hpp", repo_dir / "patch-bundle-loader/elf_backup.hpp")
    copyfile(assets / "elf_startup_timing.h", repo_dir / "shared/elf_startup_timing.h")

    loader = repo_dir / "patch-bundle-loader/main.cpp"
    replace_exact(
        loader,
        '#include "../patch-bundle/utils.hpp"',
        '#include "../patch-bundle/utils.hpp"\n#include "../shared/elf_startup_timing.h"\n#include "elf_backup.hpp"',
        label="加载器启动计时与备份",
    )
    replace_exact(
        loader,
        "int main()\n{\n    signal",
        "int main()\n{\n    const auto start_ms = elf_startup_now_ms();\n    signal",
        label="记录压缩 ELF 开始执行",
    )
    replace_exact(
        loader,
        """        size_t r = 0;
        func_ret_fmt(r = FL2_decompress(decompress_mem, decompress_size, patch_bundle_elf_data, patch_bundle_elf_len), "%ld");
        if (r == decompress_size)
        {
            create_default_folders();
            const int write_res = write_file(LOCAL_PATCH, decompress_mem, decompress_size);
            const bool write_okay = write_res == 0;
            char write_buf[32 + 1] = {};
            if (!write_okay)
            {
                snprintf(write_buf, _countof_1(write_buf), " (returned %d)", write_res);
            }
            notify("write local copy to %s is %s%s\\n", LOCAL_PATCH, write_okay ? "okay" : "failed", write_buf);
            printf("FL2_decompress for %s okay!\\n", bp);""",
        """        size_t r = 0;
        const auto decode_start_ms = elf_startup_now_ms();
        func_ret_fmt(r = FL2_decompress(decompress_mem, decompress_size, patch_bundle_elf_data, patch_bundle_elf_len), "%ld");
        const auto decode_end_ms = elf_startup_now_ms();
        if (r == decompress_size)
        {""",
        label="移除启动前的备份写入",
    )
    replace_exact(
        loader,
        """            int pid = 0;
            func_ret(pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)decompress_mem, decompress_size));
            print_load_const(notify, bp, pid, decompress_size);
            free(decompress_mem);
            return 0;
        }
        return -(__LINE__);""",
        """            const auto spawn_start_ms = elf_startup_now_ms();
            const int pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)decompress_mem, decompress_size);
            const auto spawn_end_ms = elf_startup_now_ms();
            print_load_const(notify, bp, pid, decompress_size);

            // Refresh the optional backup once the bundle has been started.
            const auto backup_start_ms = elf_startup_now_ms();
            const char* backup = "failed";
            if (mkdirs(LOCAL_PATCH) == SUCCESS || access(BIN_DIR, F_OK) == 0)
            {
                backup = save_elf_backup(LOCAL_PATCH, (const uint8_t*)decompress_mem, decompress_size);
            }
            const auto backup_end_ms = elf_startup_now_ms();
            evlog("[elf-startup] loader pid=%d bundle_pid=%d start_ms=%lld decode_ms=%lld "
                  "spawn_ms=%lld bundle_spawned_at_ms=%lld backup=%s backup_ms=%lld",
                  getpid(), pid, start_ms, elf_startup_elapsed_ms(decode_start_ms, decode_end_ms),
                  elf_startup_elapsed_ms(spawn_start_ms, spawn_end_ms), spawn_end_ms, backup,
                  elf_startup_elapsed_ms(backup_start_ms, backup_end_ms));
            free(decompress_mem);
            return 0;
        }
        evlog("[elf-startup] loader pid=%d decode_failed start_ms=%lld decode_ms=%lld",
              getpid(), start_ms, elf_startup_elapsed_ms(decode_start_ms, decode_end_ms));
        free(decompress_mem);
        return -(__LINE__);""",
        label="启动主包后更新备份并记录耗时",
    )

    bundle = repo_dir / "patch-bundle/main.cpp"
    replace_exact(
        bundle,
        '#include "utils.hpp"',
        '#include "utils.hpp"\n#include "../shared/elf_startup_timing.h"',
        label="主包启动计时头文件",
    )
    replace_exact(
        bundle,
        "int main()\n{\n    signal",
        "int main()\n{\n    const auto start_ms = elf_startup_now_ms();\n    signal",
        label="记录主包开始执行",
    )
    replace_exact(
        bundle,
        """    argv[0] = basename(patch_server_elf_path);
    func_ret(pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)patch_server_elf_data, sizeof(patch_server_elf_data)));
    print_load_constexpr(printf, argv[0], pid, sizeof(patch_server_elf_data));
    argv[0] = basename(patch_elf_path);
    func_ret(pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)patch_elf_data, sizeof(patch_elf_data)));
    print_load_constexpr(printf, argv[0], pid, sizeof(patch_elf_data));""",
        """    argv[0] = basename(patch_server_elf_path);
    const auto server_start_ms = elf_startup_now_ms();
    func_ret(pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)patch_server_elf_data, sizeof(patch_server_elf_data)));
    const auto server_end_ms = elf_startup_now_ms();
    const int server_pid = pid;
    print_load_constexpr(printf, argv[0], pid, sizeof(patch_server_elf_data));
    argv[0] = basename(patch_elf_path);
    const auto patch_start_ms = elf_startup_now_ms();
    func_ret(pid = elfldr_spawn(console_fd, (char* const*)argv, (uint8_t*)patch_elf_data, sizeof(patch_elf_data)));
    const auto patch_end_ms = elf_startup_now_ms();
    const int patch_pid = pid;
    print_load_constexpr(printf, argv[0], pid, sizeof(patch_elf_data));""",
        label="记录主包的补丁组件启动",
    )
    replace_exact(
        bundle,
        """    print_load_constexpr(printf, argv[0], pid, sizeof(patch_web_elf_data));
    return 0;""",
        """    print_load_constexpr(printf, argv[0], pid, sizeof(patch_web_elf_data));
    evlog("[elf-startup] bundle pid=%d start_ms=%lld prepare_ms=%lld server_pid=%d "
          "server_spawn_ms=%lld patch_pid=%d patch_spawn_ms=%lld",
          getpid(), start_ms, elf_startup_elapsed_ms(start_ms, server_start_ms), server_pid,
          elf_startup_elapsed_ms(server_start_ms, server_end_ms), patch_pid,
          elf_startup_elapsed_ms(patch_start_ms, patch_end_ms));
    return 0;""",
        label="记录主包启动摘要",
    )

    patch_main = repo_dir / "patch/main.cpp"
    replace_exact(
        patch_main,
        '#include "../shared/stringid.hpp"',
        '#include "../shared/stringid.hpp"\n#include "../shared/elf_startup_timing.h"',
        label="补丁初始化计时头文件",
    )
    replace_exact(
        patch_main,
        "int main(void)\n{\n#if",
        "int main(void)\n{\n    const auto start_ms = elf_startup_now_ms();\n#if",
        label="记录补丁初始化开始",
    )
    replace_exact(
        patch_main,
        """    func_ret(patch_apps());
    if (is_ps4)
    {
        func_ret(hide_apps("/system_data/priv/mms/app.db"));
    }
    return 0;""",
        """    const int patch_result = patch_apps();
    func_ret(patch_result);
    if (is_ps4)
    {
        func_ret(hide_apps("/system_data/priv/mms/app.db"));
    }
    const auto done_ms = elf_startup_now_ms();
    evlog("[elf-startup] patch-init pid=%d result=%d start_ms=%lld done_ms=%lld init_ms=%lld",
          getpid(), patch_result, start_ms, done_ms, elf_startup_elapsed_ms(start_ms, done_ms));
    return 0;""",
        label="记录补丁初始化结束",
    )

    server = repo_dir / "patch-server/server_thread.cpp"
    replace_exact(
        server,
        '#include "../shared/evlog.h"',
        '#include "../shared/elf_startup_timing.h"',
        label="补丁服务监听计时头文件",
    )
    replace_exact(
        server,
        '        evlog("server: listening on port %d", SERVER_PORT);',
        '''        evlog("server: listening on port %d [elf-startup] pid=%d at_ms=%lld",
              SERVER_PORT, getpid(), elf_startup_now_ms());''',
        label="记录补丁服务开始监听",
    )


def reduce_elf_startup_wait(repo_dir: Path) -> None:
    """Avoid internal startup handshakes and prioritize a verified metadata cache."""
    process_hook = repo_dir / "host/shellcode/shellcore_onNewProcess.cpp"
    replace_exact(
        process_hook,
        '        case sid("payload.elf"):  // PS5',
        """        // The bundle starts these components before its game patch service is ready.
        case sid("patch-server.elf"):
        case sid("patch.elf"):
        case sid("patch-web.elf"):
        case sid("payload.elf"):  // PS5""",
        label="内部组件启动不等待游戏补丁服务",
    )

    init = repo_dir / "patch/patch_shellcore.c"
    replace_exact(
        init,
        '#include "../shared/memory.h"',
        '#include "../shared/memory.h"\n#include "../shared/elf_startup_timing.h"',
        label="补丁初始化分段计时",
    )
    replace_all_exact(
        init,
        " = pid_chunk_scan(pid,",
        " = timed_startup_scan(pid,",
        required=True,
        label="测量初始化原有扫描",
    )
    replace_exact(
        init,
        "extern bool is_ps4;",
        """extern bool is_ps4;

static unsigned startup_scan_count;
static long long startup_scan_ms;
static bool startup_metadata_cache_first;

static uintptr_t timed_startup_scan(pid_t pid, uintptr_t base, uintptr_t size,
                                    const char* pattern, size_t offset)
{
    const long long begin = elf_startup_now_ms();
    const uintptr_t result = pid_chunk_scan(
        pid, base, size, pattern, offset);
    const long long elapsed = elf_startup_elapsed_ms(begin, elf_startup_now_ms());
    ++startup_scan_count;
    if (elapsed >= 0)
    {
        startup_scan_ms += elapsed;
    }
    return result;
}""",
        label="统计扫描次数和耗时",
    )
    replace_exact(
        init,
        "static void patchGetAppInfoSfo(patch_frame_context* frame, const dynlib_info* obj, const pid_t pid)",
        """static bool metadata_cache_matches(pid_t pid, uintptr_t base, size_t size,
                                   uintptr_t address, const char* pattern, size_t offset)
{
    uint8_t window[128];
    if (address < offset || address >= size || offset >= sizeof(window))
    {
        return false;
    }
    const uintptr_t position = address - offset;
    const size_t remaining = size - position;
    const size_t length = remaining < sizeof(window) ? remaining : sizeof(window);
    return userland_copyout(pid, base + position, window, length) == 0 &&
           PatternScan(window, length, pattern, offset) == (uintptr_t)(window + offset);
}

static void patchGetAppInfoSfo(patch_frame_context* frame, const dynlib_info* obj, const pid_t pid)""",
        label="用短窗口确认游戏元数据缓存是否匹配",
    )
    replace_exact(
        init,
        """    const struct sfo_pattern_entry* patterns = is_ps4 ? ps4_patterns : ps5_patterns;
    const size_t pattern_count = is_ps4 ? _countof(ps4_patterns) : _countof(ps5_patterns);

    for (size_t idx = 0; idx < pattern_count; idx++)""",
        """    const struct sfo_pattern_entry* patterns = is_ps4 ? ps4_patterns : ps5_patterns;
    const size_t pattern_count = is_ps4 ? _countof(ps4_patterns) : _countof(ps5_patterns);

    // A later firmware variant can already have a usable cache. Check it before
    // scanning the entire image for each earlier variant.
    for (size_t idx = 0; idx < pattern_count; ++idx)
    {
        const struct sfo_pattern_entry* candidate = &patterns[idx];
        gen_backup_path(FUNC_N(0), candidate->pattern, candidate->offset, patch_buf, sizeof(patch_buf));
        if (read_backup_from_disk(patch_buf, &sfo_backup, sizeof(sfo_backup)) != 0 ||
            sfo_backup.addr == 0 || sfo_backup.bytes[0] != 0xe8 ||
            mapsize < sizeof(sfo_backup.bytes) || sfo_backup.addr > mapsize - sizeof(sfo_backup.bytes) ||
            !metadata_cache_matches(pid, mapbase, mapsize, sfo_backup.addr, candidate->pattern, candidate->offset))
        {
            continue;
        }
        const uintptr_t address = mapbase + sfo_backup.addr;
        if (userland_copyin(pid, sfo_backup.bytes, address, sizeof(sfo_backup.bytes)) == 0)
        {
            call_to_getappinfo = address;
            is_new_fw_ps5 = candidate->four_args;
            startup_metadata_cache_first = true;
            break;
        }
    }
    if (!call_to_getappinfo)
    {
        memset(patch_buf, 0, sizeof(patch_buf));
        memset(&sfo_backup, 0, sizeof(sfo_backup));
    }

    for (size_t idx = 0; !call_to_getappinfo && idx < pattern_count; idx++)""",
        label="先用通过验证的元数据缓存，再走原有查找",
    )
    replace_exact(
        init,
        """void patchShellcore(const pid_t pid)
{
    debugf("shellcore pid %d\\n", pid);""",
        """void patchShellcore(const pid_t pid)
{
    const long long begin_ms = elf_startup_now_ms();
    long long process_setup_ms = -1;
    long long metadata_setup_ms = -1;
    startup_scan_count = 0;
    startup_scan_ms = 0;
    startup_metadata_cache_first = false;
    debugf("shellcore pid %d\\n", pid);""",
        label="记录 ShellCore 初始化起点",
    )
    replace_exact(
        init,
        """        patchOnNewProcess(&f, &obj, pid);
        patchGetAppInfoSfo(&f, &obj, pid);
    }
    func_ret(kill(pid, SIGCONT));
}""",
        """        const long long process_start_ms = elf_startup_now_ms();
        patchOnNewProcess(&f, &obj, pid);
        const long long metadata_start_ms = elf_startup_now_ms();
        patchGetAppInfoSfo(&f, &obj, pid);
        process_setup_ms = elf_startup_elapsed_ms(process_start_ms, metadata_start_ms);
        metadata_setup_ms = elf_startup_elapsed_ms(metadata_start_ms, elf_startup_now_ms());
    }
    func_ret(kill(pid, SIGCONT));
    evlog("[elf-startup] init-detail pid=%d total_ms=%lld process_setup_ms=%lld "
          "metadata_ms=%lld scans=%u scan_ms=%lld metadata_cache=%s",
          getpid(), elf_startup_elapsed_ms(begin_ms, elf_startup_now_ms()), process_setup_ms,
          metadata_setup_ms, startup_scan_count, startup_scan_ms,
          startup_metadata_cache_first ? "verified" : "fallback");
}""",
        label="恢复 ShellCore 后写入初始化耗时",
    )


def apply_patches(repo_dir: Path) -> None:
    web_cpp = repo_dir / "patch-web/main.cpp"
    if not web_cpp.exists():
        raise FileNotFoundError(f"未找到上游源码文件: {web_cpp}")

    # 1. [必需] 兼容上游 UTF-8 修复前后的 he()，补齐单引号转义与备注换行
    legacy_he = """static std::string he(const std::string& s)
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
}"""
    utf8_he = legacy_he.replace("o += '?';", "o += (char)c;")
    replace_exact(
        web_cpp,
        (legacy_he, utf8_he),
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

    add_installed_games_and_version_ui(web_cpp)
    add_videoout_allowlist(repo_dir, web_cpp)
    harden_shellcore_codegen(repo_dir)
    optimize_elf_startup(repo_dir)
    reduce_elf_startup_wait(repo_dir)

    # 4. WebUI 界面文案汉化
    single_replacements = [
        ('">&#9881; Settings</a></li>\\n";', '">&#9881; 设置</a></li>\\n";', "设置导航"),
        ('o << common_head("Patch Manager - Settings");', 'o << common_head("PS 补丁管理器 - 设置");', "设置页标题"),
        ('o << "<h6 style=\'margin:16px 0 10px;color:var(--txt-dim)\'>Settings</h6>\\n";',
         'o << "<h6 style=\'margin:16px 0 10px;color:var(--txt-dim)\'>全局设置</h6>\\n";', "设置副标题"),
        ('"Stored in <code class=\'code-font\'>"', '"配置文件路径：<code class=\'code-font\'>"', "配置文件路径"),
        ('o << "<p style=\'color:var(--txt-dim)\'>No settings registered.</p>\\n";',
         'o << "<p style=\'color:var(--txt-dim)\'>暂无可配置项。</p>\\n";', "无设置提示"),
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
