#pragma once

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <string_view>
#include <system_error>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include <sqlite3.h>

namespace game_version
{
struct InstalledGame
{
    bool installed = false;
    std::string version;
    std::string metadata_path;
};

using InstalledGameMap = std::unordered_map<std::string, InstalledGame>;

struct SearchRoots
{
    std::vector<std::filesystem::path> databases;
    std::vector<std::filesystem::path> app_roots;
    std::vector<std::filesystem::path> patch_roots;
    std::vector<std::filesystem::path> appmeta_roots;
};

inline SearchRoots default_roots()
{
    return {
        {
            "/system_data/priv/mms/appinfo.db",
            "/system_data/priv/mms/app.db",
        },
        {
            "/user/app",
            "/mnt/ext0/user/app",
            "/mnt/ext1/user/app",
            "/system_ex/app",
        },
        {
            "/user/patch",
            "/mnt/ext0/user/patch",
            "/mnt/ext1/user/patch",
        },
        {
            "/system_data/priv/appmeta",
            "/system_data/priv/appmeta/external",
            "/user/appmeta",
            "/user/appmeta/external",
            "/mnt/ext0/user/appmeta",
            "/mnt/ext1/user/appmeta",
        },
    };
}

inline bool is_ps5_title_id(std::string_view title_id)
{
    if (title_id.size() != 9)
    {
        return false;
    }
    const auto prefix = title_id.substr(0, 4);
    if (prefix != "PPSA" && prefix != "PPSB")
    {
        return false;
    }
    return std::all_of(title_id.begin() + 4, title_id.end(),
                       [](char ch) { return ch >= '0' && ch <= '9'; });
}

inline bool is_ps4_title_id(std::string_view title_id)
{
    if (title_id.size() != 9)
    {
        return false;
    }
    const auto prefix = title_id.substr(0, 4);
    if (prefix != "CUSA" && prefix != "CUSB")
    {
        return false;
    }
    return std::all_of(title_id.begin() + 4, title_id.end(),
                       [](char ch) { return ch >= '0' && ch <= '9'; });
}

inline std::string_view trim_ascii(std::string_view value)
{
    while (!value.empty() &&
           (value.front() == ' ' || value.front() == '\t' || value.front() == '\r' || value.front() == '\n'))
    {
        value.remove_prefix(1);
    }
    while (!value.empty() &&
           (value.back() == ' ' || value.back() == '\t' || value.back() == '\r' || value.back() == '\n'))
    {
        value.remove_suffix(1);
    }
    return value;
}

inline std::string normalize_title_id(std::string_view raw)
{
    raw = trim_ascii(raw);
    std::string tid(raw);
    for (char& ch : tid)
    {
        if (ch >= 'a' && ch <= 'z')
        {
            ch = static_cast<char>(ch - 'a' + 'A');
        }
    }
    return tid;
}

inline bool is_game_title_id(std::string_view title_id)
{
    return is_ps4_title_id(title_id) || is_ps5_title_id(title_id);
}

inline bool is_numeric_version(std::string_view value)
{
    value = trim_ascii(value);
    if (value.empty() || value.size() > 15)
    {
        return false;
    }
    bool has_dot = false;
    bool has_digit = false;
    for (const char ch : value)
    {
        if (ch >= '0' && ch <= '9')
        {
            has_digit = true;
        }
        else if (ch == '.' && has_digit)
        {
            has_dot = true;
            has_digit = false;
        }
        else
        {
            return false;
        }
    }
    return has_dot && has_digit;
}

// 按点号分段进行数值比较，避免 "01.9" > "01.10" 等字典序误判
inline int compare_versions(std::string_view lhs, std::string_view rhs)
{
    std::size_t i = 0;
    std::size_t j = 0;
    while (i < lhs.size() || j < rhs.size())
    {
        std::uint64_t a = 0;
        while (i < lhs.size() && lhs[i] != '.')
        {
            a = a * 10 + static_cast<std::uint64_t>(lhs[i] - '0');
            ++i;
        }
        if (i < lhs.size() && lhs[i] == '.')
        {
            ++i;
        }

        std::uint64_t b = 0;
        while (j < rhs.size() && rhs[j] != '.')
        {
            b = b * 10 + static_cast<std::uint64_t>(rhs[j] - '0');
            ++j;
        }
        if (j < rhs.size() && rhs[j] == '.')
        {
            ++j;
        }

        if (a < b)
        {
            return -1;
        }
        if (a > b)
        {
            return 1;
        }
    }
    return 0;
}

inline void update_higher_version(std::string& target, std::string_view candidate)
{
    candidate = trim_ascii(candidate);
    if (!is_numeric_version(candidate))
    {
        return;
    }
    if (target.empty() || compare_versions(target, candidate) < 0)
    {
        target.assign(candidate);
    }
}

using Database = std::unique_ptr<sqlite3, decltype(&sqlite3_close)>;
using Statement = std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)>;

inline std::string make_sqlite_uri(const std::filesystem::path& path, std::string_view query)
{
    const std::string raw = path.string();
    std::string uri = "file:";
    uri.reserve(raw.size() + query.size() + 16);
    for (const char ch : raw)
    {
        if (ch == '?')
        {
            uri += "%3f";
        }
        else if (ch == '#')
        {
            uri += "%23";
        }
        else if (ch == '%')
        {
            uri += "%25";
        }
        else
        {
            uri += ch;
        }
    }
    if (!query.empty())
    {
        uri += '?';
        uri += query;
    }
    return uri;
}

inline Database open_readonly_db(const std::filesystem::path& path, bool immutable)
{
    sqlite3* raw_db = nullptr;
    int rc = SQLITE_ERROR;
    if (immutable)
    {
        const auto uri = make_sqlite_uri(path, "immutable=1");
        rc = sqlite3_open_v2(uri.c_str(), &raw_db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, nullptr);
    }
    else
    {
        rc = sqlite3_open_v2(path.c_str(), &raw_db, SQLITE_OPEN_READONLY, nullptr);
    }
    Database db(raw_db, sqlite3_close);
    if (rc != SQLITE_OK || !db)
    {
        return Database(nullptr, sqlite3_close);
    }
    sqlite3_busy_timeout(db.get(), 1500);
    sqlite3_exec(db.get(), "PRAGMA temp_store=MEMORY;", nullptr, nullptr, nullptr);
    if (!immutable)
    {
        sqlite3_exec(db.get(), "PRAGMA query_only=ON;", nullptr, nullptr, nullptr);
    }
    return db;
}

inline bool is_lock_or_readonly_error(int rc)
{
    return rc == SQLITE_BUSY || rc == SQLITE_LOCKED || rc == SQLITE_READONLY ||
           rc == SQLITE_CANTOPEN || rc == SQLITE_IOERR || rc == SQLITE_PERM;
}

inline bool is_safe_identifier(std::string_view name)
{
    if (name.empty() || name.size() > 64)
    {
        return false;
    }
    return std::all_of(name.begin(), name.end(), [](char ch) {
        return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
               (ch >= '0' && ch <= '9') || ch == '_';
    });
}

// 从 JSON 片段中读取指定字符串字段值（不依赖 SQLite json_tree 扩展）
inline std::string_view extract_json_string_value(std::string_view json, std::string_view key_token, std::size_t from = 0)
{
    constexpr std::string_view whitespace = " \t\r\n";
    std::size_t pos = from;
    while ((pos = json.find(key_token, pos)) != std::string_view::npos)
    {
        const auto after_key = pos + key_token.size();
        const auto colon = json.find_first_not_of(whitespace, after_key);
        if (colon == std::string_view::npos || json[colon] != ':')
        {
            pos = after_key;
            continue;
        }
        const auto quote = json.find_first_not_of(whitespace, colon + 1);
        if (quote == std::string_view::npos || json[quote] != '"')
        {
            pos = colon + 1;
            continue;
        }
        const auto end = json.find('"', quote + 1);
        if (end == std::string_view::npos)
        {
            return {};
        }
        return json.substr(quote + 1, end - quote - 1);
    }
    return {};
}

// 同时兼容 PS5 扁平 AppInfoJson 与 field_list 数组格式，提取 PS4/PS5 版本号
inline std::string version_from_appinfo_json(std::string_view json, bool ps5)
{
    if (json.empty())
    {
        return {};
    }

    std::string content_ver;
    std::string legacy_ver;

    // 1. 扁平 JSON 键值对格式
    update_higher_version(content_ver, extract_json_string_value(json, "\"CONTENT_VERSION\""));
    update_higher_version(content_ver, extract_json_string_value(json, "\"contentVersion\""));
    update_higher_version(legacy_ver, extract_json_string_value(json, "\"APP_VER\""));
    update_higher_version(legacy_ver, extract_json_string_value(json, "\"VERSION\""));

    // 2. field_list 键值对对象数组格式：{"key":"APP_VER","data":"01.28"} 或 {"key":"CONTENT_VERSION","val":"..."}
    constexpr std::string_view key_token = "\"key\"";
    std::size_t scan = 0;
    while ((scan = json.find(key_token, scan)) != std::string_view::npos)
    {
        const auto field_name = extract_json_string_value(json, key_token, scan);
        scan += key_token.size();
        if (field_name != "CONTENT_VERSION" && field_name != "APP_VER" && field_name != "VERSION")
        {
            continue;
        }
        const auto obj_start = json.rfind('{', scan);
        const auto obj_end = json.find('}', scan);
        if (obj_start == std::string_view::npos || obj_end == std::string_view::npos || obj_end <= obj_start)
        {
            continue;
        }
        const auto obj = json.substr(obj_start, obj_end - obj_start + 1);
        auto val = extract_json_string_value(obj, "\"data\"");
        if (val.empty())
        {
            val = extract_json_string_value(obj, "\"val\"");
        }
        if (val.empty())
        {
            val = extract_json_string_value(obj, "\"value\"");
        }
        if (field_name == "CONTENT_VERSION")
        {
            update_higher_version(content_ver, val);
        }
        else
        {
            update_higher_version(legacy_ver, val);
        }
    }

    if (ps5)
    {
        return !content_ver.empty() ? content_ver : legacy_ver;
    }
    std::string best = legacy_ver;
    update_higher_version(best, content_ver);
    return best;
}

inline void apply_version_field(InstalledGame& game, bool ps5, std::string_view field, std::string_view value, bool& has_ps5_content_ver)
{
    value = trim_ascii(value);
    if (!is_numeric_version(value))
    {
        return;
    }
    if (ps5)
    {
        if (field == "CONTENT_VERSION")
        {
            if (!has_ps5_content_ver)
            {
                game.version.assign(value);
                has_ps5_content_ver = true;
            }
            else
            {
                update_higher_version(game.version, value);
            }
        }
        else if (!has_ps5_content_ver && (field == "APP_VER" || field == "VERSION"))
        {
            update_higher_version(game.version, value);
        }
        return;
    }
    if (field == "APP_VER" || field == "VERSION" || field == "CONTENT_VERSION")
    {
        update_higher_version(game.version, value);
    }
}

inline bool query_database_connection(sqlite3* db, InstalledGameMap& games, const std::string& filter_title_id, bool& retry_immutable)
{
    bool any_table_queried = false;
    std::unordered_set<std::string> ps5_content_ver_titles;

    // 1. 查询 tbl_appinfo（PS4 的 app.db 与 PS5 的 appinfo.db）
    {
        const char* sql = filter_title_id.empty()
                              ? "SELECT titleId, key, val FROM tbl_appinfo "
                                "WHERE key IN ('APP_VER', 'VERSION', 'CONTENT_VERSION', 'TITLE_ID')"
                              : "SELECT titleId, key, val FROM tbl_appinfo "
                                "WHERE titleId = ?1 AND key IN ('APP_VER', 'VERSION', 'CONTENT_VERSION', 'TITLE_ID')";
        sqlite3_stmt* raw = nullptr;
        const int prep = sqlite3_prepare_v2(db, sql, -1, &raw, nullptr);
        Statement stmt(raw, sqlite3_finalize);
        if (prep == SQLITE_OK)
        {
            if (filter_title_id.empty() ||
                sqlite3_bind_text(stmt.get(), 1, filter_title_id.c_str(), -1, SQLITE_TRANSIENT) == SQLITE_OK)
            {
                any_table_queried = true;
                int step_rc = SQLITE_OK;
                while ((step_rc = sqlite3_step(stmt.get())) == SQLITE_ROW)
                {
                    const auto* raw_tid = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 0));
                    const auto* raw_key = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 1));
                    const auto* raw_val = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 2));
                    if (!raw_tid || !raw_key)
                    {
                        continue;
                    }
                    const std::string tid = normalize_title_id(raw_tid);
                    if (!is_game_title_id(tid))
                    {
                        continue;
                    }
                    auto& game = games[tid];
                    game.installed = true;
                    if (raw_val)
                    {
                        bool has_cv = ps5_content_ver_titles.count(tid) > 0;
                        apply_version_field(game, is_ps5_title_id(tid), raw_key, raw_val, has_cv);
                        if (has_cv)
                        {
                            ps5_content_ver_titles.insert(tid);
                        }
                    }
                }
                if (is_lock_or_readonly_error(step_rc))
                {
                    retry_immutable = true;
                }
            }
        }
        else if (is_lock_or_readonly_error(prep))
        {
            retry_immutable = true;
        }
    }

    // 2. 查询 tbl_contentinfo（PS5 的 app.db，同时覆盖 PS4 与 PS5 游戏）
    {
        const char* sql_with_meta = filter_title_id.empty()
                                        ? "SELECT titleId, AppInfoJson, metaDataPath FROM tbl_contentinfo"
                                        : "SELECT titleId, AppInfoJson, metaDataPath FROM tbl_contentinfo WHERE titleId = ?1";
        const char* sql_basic = filter_title_id.empty()
                                    ? "SELECT titleId, AppInfoJson FROM tbl_contentinfo"
                                    : "SELECT titleId, AppInfoJson FROM tbl_contentinfo WHERE titleId = ?1";
        sqlite3_stmt* raw = nullptr;
        bool has_meta_col = true;
        int prep = sqlite3_prepare_v2(db, sql_with_meta, -1, &raw, nullptr);
        if (prep != SQLITE_OK && !is_lock_or_readonly_error(prep))
        {
            has_meta_col = false;
            prep = sqlite3_prepare_v2(db, sql_basic, -1, &raw, nullptr);
        }
        Statement stmt(raw, sqlite3_finalize);
        if (prep == SQLITE_OK)
        {
            if (filter_title_id.empty() ||
                sqlite3_bind_text(stmt.get(), 1, filter_title_id.c_str(), -1, SQLITE_TRANSIENT) == SQLITE_OK)
            {
                any_table_queried = true;
                int step_rc = SQLITE_OK;
                while ((step_rc = sqlite3_step(stmt.get())) == SQLITE_ROW)
                {
                    const auto* raw_tid = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 0));
                    const auto* raw_json = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 1));
                    const auto* raw_meta = has_meta_col ? reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 2)) : nullptr;
                    if (!raw_tid)
                    {
                        continue;
                    }
                    const std::string tid = normalize_title_id(raw_tid);
                    if (!is_game_title_id(tid))
                    {
                        continue;
                    }
                    auto& game = games[tid];
                    game.installed = true;
                    if (raw_meta && raw_meta[0] && game.metadata_path.empty())
                    {
                        game.metadata_path = raw_meta;
                    }
                    if (raw_json && raw_json[0])
                    {
                        const auto parsed = version_from_appinfo_json(raw_json, is_ps5_title_id(tid));
                        update_higher_version(game.version, parsed);
                    }
                }
                if (is_lock_or_readonly_error(step_rc))
                {
                    retry_immutable = true;
                }
            }
        }
        else if (is_lock_or_readonly_error(prep))
        {
            retry_immutable = true;
        }
    }

    // 3. 查询 PS4 的 tbl_appbrowse_* 用户桌面索引表，兜底登记已安装游戏与 metaDataPath
    {
        std::vector<std::string> browse_tables;
        sqlite3_stmt* raw = nullptr;
        const int prep = sqlite3_prepare_v2(
            db,
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'tbl_appbrowse_%'",
            -1, &raw, nullptr);
        Statement stmt(raw, sqlite3_finalize);
        if (prep == SQLITE_OK)
        {
            int step_rc = SQLITE_OK;
            while ((step_rc = sqlite3_step(stmt.get())) == SQLITE_ROW)
            {
                const auto* tname = reinterpret_cast<const char*>(sqlite3_column_text(stmt.get(), 0));
                if (tname && is_safe_identifier(tname))
                {
                    browse_tables.emplace_back(tname);
                }
            }
            if (is_lock_or_readonly_error(step_rc))
            {
                retry_immutable = true;
            }
        }
        else if (is_lock_or_readonly_error(prep))
        {
            retry_immutable = true;
        }

        for (const auto& table : browse_tables)
        {
            const std::string sql_with_meta = filter_title_id.empty()
                                                  ? ("SELECT titleId, metaDataPath FROM \"" + table + "\"")
                                                  : ("SELECT titleId, metaDataPath FROM \"" + table + "\" WHERE titleId = ?1");
            const std::string sql_basic = filter_title_id.empty()
                                              ? ("SELECT titleId FROM \"" + table + "\"")
                                              : ("SELECT titleId FROM \"" + table + "\" WHERE titleId = ?1");
            sqlite3_stmt* brow_raw = nullptr;
            bool has_meta_col = true;
            int brow_prep = sqlite3_prepare_v2(db, sql_with_meta.c_str(), -1, &brow_raw, nullptr);
            if (brow_prep != SQLITE_OK && !is_lock_or_readonly_error(brow_prep))
            {
                has_meta_col = false;
                brow_prep = sqlite3_prepare_v2(db, sql_basic.c_str(), -1, &brow_raw, nullptr);
            }
            Statement brow_stmt(brow_raw, sqlite3_finalize);
            if (brow_prep != SQLITE_OK)
            {
                if (is_lock_or_readonly_error(brow_prep))
                {
                    retry_immutable = true;
                }
                continue;
            }
            if (!filter_title_id.empty() &&
                sqlite3_bind_text(brow_stmt.get(), 1, filter_title_id.c_str(), -1, SQLITE_TRANSIENT) != SQLITE_OK)
            {
                continue;
            }
            any_table_queried = true;
            int step_rc = SQLITE_OK;
            while ((step_rc = sqlite3_step(brow_stmt.get())) == SQLITE_ROW)
            {
                const auto* raw_tid = reinterpret_cast<const char*>(sqlite3_column_text(brow_stmt.get(), 0));
                const auto* raw_meta = has_meta_col ? reinterpret_cast<const char*>(sqlite3_column_text(brow_stmt.get(), 1)) : nullptr;
                if (!raw_tid)
                {
                    continue;
                }
                const std::string tid = normalize_title_id(raw_tid);
                if (!is_game_title_id(tid))
                {
                    continue;
                }
                auto& game = games[tid];
                game.installed = true;
                if (raw_meta && raw_meta[0] && game.metadata_path.empty())
                {
                    game.metadata_path = raw_meta;
                }
            }
            if (is_lock_or_readonly_error(step_rc))
            {
                retry_immutable = true;
            }
        }
    }

    return any_table_queried;
}

inline void load_from_database(const std::filesystem::path& path, InstalledGameMap& games, const std::string& filter_title_id = {})
{
    std::error_code ec;
    if (!std::filesystem::is_regular_file(path, ec))
    {
        return;
    }

    bool retry_immutable = false;
    if (auto db = open_readonly_db(path, false))
    {
        const bool queried = query_database_connection(db.get(), games, filter_title_id, retry_immutable);
        if (queried && !retry_immutable)
        {
            return;
        }
    }
    else
    {
        retry_immutable = true;
    }

    // 标准只读遇到 WAL/文件锁/只读目录冲突时，使用 immutable=1 绕过锁再读取一次
    if (retry_immutable)
    {
        if (auto db = open_readonly_db(path, true))
        {
            bool ignored = false;
            query_database_connection(db.get(), games, filter_title_id, ignored);
        }
    }
}

inline std::string read_manifest(const std::filesystem::path& path)
{
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    if (!file)
    {
        return {};
    }
    const auto size = file.tellg();
    if (size <= 0 || size > 256 * 1024)
    {
        return {};
    }
    std::string contents(static_cast<std::size_t>(size), '\0');
    file.seekg(0);
    if (!file.read(contents.data(), static_cast<std::streamsize>(contents.size())))
    {
        return {};
    }
    return contents;
}

inline std::string from_ps5_manifest(std::string_view contents)
{
    const auto value = extract_json_string_value(contents, "\"contentVersion\"");
    return is_numeric_version(value) ? std::string(trim_ascii(value)) : std::string();
}

inline std::uint32_t little_endian(std::string_view contents, std::size_t offset, std::size_t count)
{
    std::uint32_t value = 0;
    for (std::size_t i = 0; i < count; ++i)
    {
        value |= static_cast<std::uint32_t>(static_cast<unsigned char>(contents[offset + i])) << (8 * i);
    }
    return value;
}

inline std::uint32_t big_endian(std::string_view contents, std::size_t offset, std::size_t count)
{
    std::uint32_t value = 0;
    for (std::size_t i = 0; i < count; ++i)
    {
        value = (value << 8) | static_cast<std::uint32_t>(static_cast<unsigned char>(contents[offset + i]));
    }
    return value;
}

inline std::string from_ps4_manifest(std::string_view contents)
{
    constexpr std::size_t header_size = 20;
    constexpr std::size_t entry_size = 16;
    if (contents.size() < header_size || contents.substr(0, 4) != std::string_view("\0PSF", 4))
    {
        return {};
    }
    const auto key_table = little_endian(contents, 8, 4);
    const auto data_table = little_endian(contents, 12, 4);
    const auto entries = little_endian(contents, 16, 4);
    if (key_table < header_size || key_table > data_table || data_table > contents.size() ||
        entries > (key_table - header_size) / entry_size)
    {
        return {};
    }

    std::string version;
    for (std::size_t i = 0; i < entries; ++i)
    {
        const auto entry = header_size + i * entry_size;
        const auto key_offset = little_endian(contents, entry, 2);
        const auto format = little_endian(contents, entry + 2, 2);
        const auto size = little_endian(contents, entry + 4, 4);
        const auto data_offset = little_endian(contents, entry + 12, 4);
        if ((format != 0x0204 && format != 0x0004) || key_offset >= data_table - key_table ||
            data_offset > contents.size() - data_table || size > contents.size() - data_table - data_offset)
        {
            continue;
        }
        const auto key_start = static_cast<std::size_t>(key_table) + key_offset;
        const auto key_end = contents.find('\0', key_start);
        if (key_end == std::string_view::npos || key_end >= data_table)
        {
            continue;
        }
        const auto key = contents.substr(key_start, key_end - key_start);
        if (key == "APP_VER" || key == "VERSION")
        {
            const auto value = contents.substr(static_cast<std::size_t>(data_table) + data_offset, size);
            const auto number = value.substr(0, value.find('\0'));
            update_higher_version(version, number);
        }
    }
    return version;
}

// 直接从 PS4 CNT PKG（app.pkg / patch.pkg）头部明文提取内置 param.sfo，避免全量读大文件
inline std::string from_ps4_pkg(const std::filesystem::path& pkg_path)
{
    std::ifstream file(pkg_path, std::ios::binary);
    if (!file)
    {
        return {};
    }

    std::string header(0x20, '\0');
    if (!file.read(header.data(), static_cast<std::streamsize>(header.size())))
    {
        return {};
    }
    if (header.substr(0, 4) != std::string_view("\x7f""CNT", 4))
    {
        return {};
    }

    const std::uint32_t entry_count = big_endian(header, 0x10, 4);
    const std::uint32_t entry_table_offset = big_endian(header, 0x18, 4);
    if (entry_count == 0 || entry_count > 4096 || entry_table_offset < 0x20)
    {
        return {};
    }

    constexpr std::size_t entry_size = 32;
    std::string table(static_cast<std::size_t>(entry_count) * entry_size, '\0');
    file.seekg(static_cast<std::streamoff>(entry_table_offset));
    if (!file.read(table.data(), static_cast<std::streamsize>(table.size())))
    {
        return {};
    }

    for (std::uint32_t i = 0; i < entry_count; ++i)
    {
        const std::size_t off = static_cast<std::size_t>(i) * entry_size;
        const std::uint32_t entry_id = big_endian(table, off, 4);
        if (entry_id != 0x00001000u)
        {
            continue;
        }
        const std::uint32_t flags1 = big_endian(table, off + 8, 4);
        const std::uint32_t data_offset = big_endian(table, off + 16, 4);
        const std::uint32_t data_size = big_endian(table, off + 20, 4);
        if ((flags1 & 0x80000000u) != 0 || data_size < 20 || data_size > 256 * 1024)
        {
            continue;
        }
        std::string sfo(static_cast<std::size_t>(data_size), '\0');
        file.seekg(static_cast<std::streamoff>(data_offset));
        if (!file.read(sfo.data(), static_cast<std::streamsize>(sfo.size())))
        {
            continue;
        }
        const auto ver = from_ps4_manifest(sfo);
        if (!ver.empty())
        {
            return ver;
        }
    }
    return {};
}

inline void enrich_game_version_from_files(const std::string& title_id,
                                           InstalledGame& game,
                                           const SearchRoots& roots,
                                           const std::vector<std::filesystem::path>& app_dirs,
                                           const std::vector<std::filesystem::path>& patch_dirs)
{
    const bool ps5 = is_ps5_title_id(title_id);
    std::vector<std::filesystem::path> manifest_paths;

    auto add_manifest_candidates = [&](const std::filesystem::path& dir) {
        if (dir.empty())
        {
            return;
        }
        if (ps5)
        {
            manifest_paths.push_back(dir / "param.json");
        }
        else
        {
            manifest_paths.push_back(dir / "param.sfo");
            manifest_paths.push_back(dir / "PARAM.SFO");
        }
    };

    if (!game.metadata_path.empty())
    {
        const std::filesystem::path meta_dir(game.metadata_path);
        add_manifest_candidates(meta_dir);
        // PS4 数据库中的 metaDataPath 常指向 /user/appmeta，而 param.sfo 位于 /system_data/priv/appmeta
        constexpr std::string_view user_prefix = "/user/appmeta/";
        if (game.metadata_path.rfind(user_prefix, 0) == 0)
        {
            add_manifest_candidates(std::filesystem::path("/system_data/priv/appmeta") /
                                    game.metadata_path.substr(user_prefix.size()));
        }
    }

    for (const auto& meta_root : roots.appmeta_roots)
    {
        add_manifest_candidates(meta_root / title_id);
    }
    for (const auto& app_dir : app_dirs)
    {
        add_manifest_candidates(app_dir / "sce_sys");
    }

    for (const auto& path : manifest_paths)
    {
        const auto contents = read_manifest(path);
        if (contents.empty())
        {
            continue;
        }
        const auto parsed = ps5 ? from_ps5_manifest(contents) : from_ps4_manifest(contents);
        update_higher_version(game.version, parsed);
        if (ps5 && !game.version.empty())
        {
            return;
        }
    }

    // PS4 兜底：从 patch.pkg / app.pkg 头部明文读取内置 param.sfo，防止数据库或 appmeta 缺失
    if (!ps5)
    {
        for (const auto& patch_dir : patch_dirs)
        {
            update_higher_version(game.version, from_ps4_pkg(patch_dir / "patch.pkg"));
        }
        if (game.version.empty())
        {
            for (const auto& app_dir : app_dirs)
            {
                update_higher_version(game.version, from_ps4_pkg(app_dir / "app.pkg"));
            }
        }
    }
}

// 批量扫描本机所有已安装 PS4/PS5 游戏及版本号（列表页 O(1) 次查库）
inline InstalledGameMap load_installed_games(const SearchRoots& roots = default_roots())
{
    InstalledGameMap games;
    for (const auto& db_path : roots.databases)
    {
        load_from_database(db_path, games);
    }

    std::unordered_map<std::string, std::vector<std::filesystem::path>> app_dirs_map;
    std::unordered_map<std::string, std::vector<std::filesystem::path>> patch_dirs_map;

    auto scan_roots = [&](const std::vector<std::filesystem::path>& dir_roots,
                          std::unordered_map<std::string, std::vector<std::filesystem::path>>& dest) {
        for (const auto& root : dir_roots)
        {
            std::error_code ec;
            if (!std::filesystem::is_directory(root, ec))
            {
                continue;
            }
            for (const auto& entry : std::filesystem::directory_iterator(root, ec))
            {
                if (ec)
                {
                    break;
                }
                std::error_code dir_ec;
                if (!entry.is_directory(dir_ec))
                {
                    continue;
                }
                const auto name = normalize_title_id(entry.path().filename().string());
                if (!is_game_title_id(name))
                {
                    continue;
                }
                games[name].installed = true;
                dest[name].push_back(entry.path());
            }
        }
    };

    scan_roots(roots.app_roots, app_dirs_map);
    scan_roots(roots.patch_roots, patch_dirs_map);

    for (auto& [tid, game] : games)
    {
        const auto app_it = app_dirs_map.find(tid);
        const auto patch_it = patch_dirs_map.find(tid);
        const bool has_patch_dir = patch_it != patch_dirs_map.end() && !patch_it->second.empty();
        // 版本为空、仅有基础版 01.00 或 PS4 存在补丁目录时，用本地 param.sfo / patch.pkg 取最高版本
        if (game.version.empty() || (is_ps4_title_id(tid) && (has_patch_dir || game.version == "01.00")))
        {
            static const std::vector<std::filesystem::path> empty_dirs;
            enrich_game_version_from_files(
                tid,
                game,
                roots,
                app_it != app_dirs_map.end() ? app_it->second : empty_dirs,
                has_patch_dir ? patch_it->second : empty_dirs);
        }
    }

    return games;
}

inline InstalledGame lookup_installed_game(const std::string& raw_title_id, const SearchRoots& roots = default_roots())
{
    const std::string title_id = normalize_title_id(raw_title_id);
    if (!is_game_title_id(title_id))
    {
        return {};
    }

    InstalledGameMap games;
    for (const auto& db_path : roots.databases)
    {
        load_from_database(db_path, games, title_id);
    }

    std::vector<std::filesystem::path> app_dirs;
    for (const auto& root : roots.app_roots)
    {
        const auto candidate = root / title_id;
        std::error_code ec;
        if (std::filesystem::is_directory(candidate, ec))
        {
            games[title_id].installed = true;
            app_dirs.push_back(candidate);
        }
    }

    std::vector<std::filesystem::path> patch_dirs;
    for (const auto& root : roots.patch_roots)
    {
        const auto candidate = root / title_id;
        std::error_code ec;
        if (std::filesystem::is_directory(candidate, ec))
        {
            games[title_id].installed = true;
            patch_dirs.push_back(candidate);
        }
    }

    const auto found = games.find(title_id);
    if (found == games.end() || !found->second.installed)
    {
        return {};
    }

    InstalledGame result = found->second;
    if (result.version.empty() || (is_ps4_title_id(title_id) && (!patch_dirs.empty() || result.version == "01.00")))
    {
        enrich_game_version_from_files(title_id, result, roots, app_dirs, patch_dirs);
    }
    return result;
}

inline std::string installed_version(const std::string& title_id, const SearchRoots& roots = default_roots())
{
    return lookup_installed_game(title_id, roots).version;
}
} // namespace game_version
