#pragma once

#include "path.h"

#include <sys/stat.h>

#define VIDEOOUT_120HZ_DIR "videoout_120hz"

inline bool videoout_120hz_enabled(const char* title_id)
{
    constexpr auto title_offset = sizeof(USER_PATCH_PATH "/" VIDEOOUT_120HZ_DIR);
    char path[] = USER_PATCH_PATH "/" VIDEOOUT_120HZ_DIR "/000000000";
    for (unsigned int i = 0; i < 9; ++i)
    {
        const char ch = title_id[i];
        if (i < 4 ? (ch < 'A' || ch > 'Z') : (ch < '0' || ch > '9'))
        {
            return false;
        }
        path[title_offset + i] = ch;
    }

    struct stat entry;
    return title_id[9] == '\0' && stat(path, &entry) == 0 && S_ISREG(entry.st_mode);
}
