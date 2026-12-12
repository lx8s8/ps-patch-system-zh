#!/usr/bin/env python3
"""Exercise ELF backup reuse and replacement on a native filesystem."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HEADERS = Path(__file__).resolve().parent.parent / "patches"
COMPILER = shutil.which("clang++") or shutil.which("g++")


@unittest.skipUnless(os.name == "posix" and COMPILER, "POSIX C++ compiler unavailable")
class ElfBackupTests(unittest.TestCase):
    def test_reuse_and_atomic_replacement(self):
        source = r'''
#include "elf_backup.hpp"

#include <cassert>
#include <string_view>
#include <vector>

int main(int argc, char** argv) {
    assert(argc == 3);
    std::vector<std::uint8_t> image(32769, 0x7f);
    const auto save = [&](const char* path) -> std::string_view {
        return save_elf_backup(path, image.data(), image.size());
    };
    assert(save(argv[1]) == "written");
    assert(save(argv[1]) == "unchanged");
    image.back() = 0x55;
    assert(save(argv[1]) == "written");
    assert(elf_backup_matches(argv[1], image.data(), image.size()));
    assert(save(argv[2]) == "failed");
    assert(elf_backup_matches(argv[1], image.data(), image.size()));
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cpp = root / "test.cpp"
            exe = root / "test"
            backup = root / "patch-bundle.elf"
            blocked = root / "blocked"
            blocked.mkdir()
            cpp.write_text(source, encoding="utf-8")
            subprocess.run(
                [COMPILER, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                 "-I", str(HEADERS), str(cpp), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe), str(backup), str(blocked)], check=True)
            self.assertTrue(blocked.is_dir())
            self.assertEqual(list(root.glob("*.tmp.*")), [])


if __name__ == "__main__":
    unittest.main()
