#pragma once

#include <time.h>

#include "evlog.h"

static inline long long elf_startup_now_ms(void)
{
    struct timespec now = {};
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0)
    {
        return -1;
    }
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static inline long long elf_startup_elapsed_ms(long long start, long long end)
{
    return start >= 0 && end >= start ? end - start : -1;
}
