#pragma once

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <sys/stat.h>
#include <unistd.h>

inline bool elf_backup_matches(const char* path, const std::uint8_t* bytes, std::size_t size)
{
    FILE* file = fopen(path, "rb");
    if (!file)
    {
        return false;
    }

    struct stat info = {};
    bool matches = fstat(fileno(file), &info) == 0 && S_ISREG(info.st_mode) &&
                   info.st_size >= 0 && static_cast<std::uintmax_t>(info.st_size) == size;
    std::uint8_t chunk[16384];
    for (std::size_t offset = 0; matches && offset < size;)
    {
        const std::size_t remaining = size - offset;
        const std::size_t count = remaining < sizeof(chunk) ? remaining : sizeof(chunk);
        matches = fread(chunk, 1, count, file) == count &&
                  memcmp(chunk, bytes + offset, count) == 0;
        offset += count;
    }
    fclose(file);
    return matches;
}

inline const char* save_elf_backup(const char* path, const std::uint8_t* bytes, std::size_t size)
{
    if (elf_backup_matches(path, bytes, size))
    {
        return "unchanged";
    }

    std::string temporary = std::string(path) + ".tmp.XXXXXX";
    const int fd = mkstemp(temporary.data());
    if (fd < 0)
    {
        return "failed";
    }

    FILE* file = fdopen(fd, "wb");
    if (!file)
    {
        close(fd);
        unlink(temporary.c_str());
        return "failed";
    }
    const bool written = fwrite(bytes, 1, size, file) == size;
    const bool closed = fclose(file) == 0;
    if (written && closed && rename(temporary.c_str(), path) == 0)
    {
        return "written";
    }
    unlink(temporary.c_str());
    return "failed";
}
