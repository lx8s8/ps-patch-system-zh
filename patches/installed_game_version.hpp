#pragma once

#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <string_view>
#include <system_error>

#include <sqlite3.h>

namespace game_version
{
inline bool is_numeric_version(std::string_view value)
{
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

using Statement = std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)>;

inline Statement query_title(sqlite3* db, const char* sql, const std::string& title_id)
{
    sqlite3_stmt* raw = nullptr;
    const int prepared = sqlite3_prepare_v2(db, sql, -1, &raw, nullptr);
    Statement statement(raw, sqlite3_finalize);
    if (prepared != SQLITE_OK ||
        sqlite3_bind_text(statement.get(), 1, title_id.c_str(), -1, SQLITE_TRANSIENT) != SQLITE_OK)
    {
        statement.reset();
    }
    return statement;
}

inline std::string from_database(const std::filesystem::path& path, const std::string& title_id, bool ps5)
{
    sqlite3* raw_db = nullptr;
    const int opened = sqlite3_open_v2(path.c_str(), &raw_db, SQLITE_OPEN_READONLY, nullptr);
    const std::unique_ptr<sqlite3, decltype(&sqlite3_close)> db(raw_db, sqlite3_close);
    if (opened != SQLITE_OK)
    {
        return {};
    }

    const char* sql = "SELECT key, val FROM tbl_appinfo WHERE titleId = ?1 "
                      "AND key IN ('APP_VER', 'VERSION', 'CONTENT_VERSION')";
    const auto statement = query_title(db.get(), sql, title_id);

    std::string version;
    while (statement && sqlite3_step(statement.get()) == SQLITE_ROW)
    {
        const auto* key = reinterpret_cast<const char*>(sqlite3_column_text(statement.get(), 0));
        const auto* value = reinterpret_cast<const char*>(sqlite3_column_text(statement.get(), 1));
        if (!key || !value || !is_numeric_version(value))
        {
            continue;
        }
        const std::string_view field(key);
        if (ps5 && field == "CONTENT_VERSION")
        {
            return value;
        }
        if (!ps5 && (field == "APP_VER" || field == "VERSION") && version < value)
        {
            version = value;
        }
    }

    if (ps5)
    {
        // Some system databases store version fields inside AppInfoJson.
        // On SQLite builds without JSON support the caller can still read param.json.
        const char* content_sql = R"sql(
            SELECT CASE WHEN info.key = 'CONTENT_VERSION' THEN info.atom
                        ELSE json_extract(content.AppInfoJson, info.path || '.data') END
            FROM tbl_contentinfo AS content,
                 json_tree(CASE WHEN json_valid(content.AppInfoJson) THEN content.AppInfoJson END) AS info
            WHERE content.titleId = ?1
              AND ((info.key = 'CONTENT_VERSION' AND info.type = 'text')
                   OR (info.key = 'key' AND info.atom = 'CONTENT_VERSION'))
        )sql";
        const auto contents = query_title(db.get(), content_sql, title_id);
        while (contents && sqlite3_step(contents.get()) == SQLITE_ROW)
        {
            const auto* value = reinterpret_cast<const char*>(sqlite3_column_text(contents.get(), 0));
            if (value && is_numeric_version(value))
            {
                return value;
            }
        }
    }
    return version;
}

inline std::string read_manifest(const std::filesystem::path& path)
{
    std::ifstream file(path, std::ios::binary | std::ios::ate);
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
    constexpr std::string_view field = "\"contentVersion\"";
    constexpr auto whitespace = " \t\r\n";
    const auto key = contents.find(field);
    if (key == std::string_view::npos)
    {
        return {};
    }
    const auto colon = contents.find_first_not_of(whitespace, key + field.size());
    if (colon == std::string_view::npos || contents[colon] != ':')
    {
        return {};
    }
    const auto quote = contents.find_first_not_of(whitespace, colon + 1);
    if (quote == std::string_view::npos || contents[quote] != '"')
    {
        return {};
    }
    const auto end = contents.find('"', quote + 1);
    if (end == std::string_view::npos)
    {
        return {};
    }
    const auto value = contents.substr(quote + 1, end - quote - 1);
    return is_numeric_version(value) ? std::string(value) : std::string();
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
        if (key_end >= data_table)
        {
            continue;
        }
        const auto key = contents.substr(key_start, key_end - key_start);
        if (key == "APP_VER" || key == "VERSION")
        {
            const auto value = contents.substr(static_cast<std::size_t>(data_table) + data_offset, size);
            const auto number = value.substr(0, value.find('\0'));
            if (is_numeric_version(number) && version.compare(number) < 0)
            {
                version.assign(number);
            }
        }
    }
    return version;
}

inline std::string installed_version(const std::string& title_id)
{
    const auto prefix = title_id.substr(0, 4);
    const bool ps5 = prefix == "PPSA" || prefix == "PPSB";
    const bool ps4 = prefix == "CUSA" || prefix == "CUSB";
    if ((!ps4 && !ps5) || title_id.size() != 9 ||
        !std::all_of(title_id.begin() + 4, title_id.end(), [](char c) { return c >= '0' && c <= '9'; }))
    {
        return {};
    }

    for (const auto* path : {"/system_data/priv/mms/appinfo.db", "/system_data/priv/mms/app.db"})
    {
        const auto version = from_database(path, title_id, ps5);
        if (!version.empty())
        {
            return version;
        }
    }

    std::filesystem::path install_dir;
    for (const auto* root : {"/user/app", "/mnt/ext0/user/app", "/mnt/ext1/user/app", "/system_ex/app"})
    {
        const auto candidate = std::filesystem::path(root) / title_id;
        std::error_code error;
        if (std::filesystem::is_directory(candidate, error))
        {
            install_dir = candidate;
            break;
        }
    }
    if (install_dir.empty())
    {
        return {};
    }

    const auto* filename = ps5 ? "param.json" : "param.sfo";
    const std::filesystem::path candidates[] = {
        std::filesystem::path("/system_data/priv/appmeta") / title_id / filename,
        std::filesystem::path("/system_data/priv/appmeta/external") / title_id / filename,
        std::filesystem::path("/user/appmeta") / title_id / filename,
        install_dir / "sce_sys" / filename,
    };
    for (const auto& path : candidates)
    {
        const auto contents = read_manifest(path);
        const auto version = ps5 ? from_ps5_manifest(contents) : from_ps4_manifest(contents);
        if (!version.empty())
        {
            return version;
        }
    }
    return {};
}
} // namespace game_version
