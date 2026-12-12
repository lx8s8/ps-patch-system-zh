#!/usr/bin/env python3
"""Regression tests for the injected ShellCore's alignment-safe build."""

import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("patch_system_zh", ROOT / "patches/patch_system_zh.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

ORIGINAL = """#!/bin/bash
set -e
compile_asm $PS4_PAYLOAD_SDK/bin/orbis-clang++ shellcode/user_load_prx.cpp _ps4 -O2
compile_asm $PS4_PAYLOAD_SDK/bin/orbis-clang++ shellcode/shellcore.cpp _ps4 -O2
compile_asm $PS5_PAYLOAD_SDK/bin/prospero-clang++ shellcode/user_videoout_120hz.cpp _ps5 -O2
"""


class ShellcoreCodegenTests(unittest.TestCase):
    def test_only_shellcore_compilation_is_hardened_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "host").mkdir()
            script = repo / "host/shellcode_build.sh"
            script.write_text(ORIGINAL, encoding="utf-8")
            patcher.harden_shellcore_codegen(repo)
            first = script.read_text(encoding="utf-8")
            patcher.harden_shellcore_codegen(repo)
            self.assertEqual(first, script.read_text(encoding="utf-8"))
            self.assertIn('shellcode/shellcore.cpp _ps4 "-O2 -mno-sse -mno-sse2"', first)
            self.assertIn('refusing unsafe build', first)
            self.assertIn('shellcode/user_load_prx.cpp _ps4 -O2', first)
            self.assertIn('shellcode/user_videoout_120hz.cpp _ps5 -O2', first)

    def test_unknown_upstream_build_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "host").mkdir()
            (repo / "host/shellcode_build.sh").write_text("# changed upstream\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                patcher.harden_shellcore_codegen(repo)

    @unittest.skipUnless(shutil.which("bash"), "Bash unavailable")
    def test_rejects_failed_empty_or_simd_assembly(self):
        stub = '''
test_case=$1
emit_assembly() {
    case "$test_case" in
        failed) echo 'mov eax, 1'; return 42 ;;
        empty) return 0 ;;
        simd) echo 'movaps xmm0, xmm1' ;;
        valid) echo 'mov eax, 1' ;;
    esac
}
compile_asm() {
    if [[ $2 == shellcode/shellcore.cpp ]]; then
        emit_assembly | cat > shellcore_ps4.txt
    fi
}
'''
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "host").mkdir()
            script = repo / "host/shellcode_build.sh"
            script.write_bytes(ORIGINAL.replace("set -e\n", "set -e\n" + stub).encode("utf-8"))
            patcher.harden_shellcore_codegen(repo)
            # Bash expects LF line endings, including when the patcher runs on Windows.
            script.write_bytes(script.read_text(encoding="utf-8").encode("utf-8"))
            for case, status in (("failed", 42), ("empty", 1), ("simd", 1), ("valid", 0)):
                with self.subTest(case=case):
                    result = subprocess.run(
                        ["bash", "host/shellcode_build.sh", case], cwd=repo,
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, status, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("clang++") or shutil.which("g++"), "native C++ compiler unavailable")
    def test_videoout_allowlist_still_applies_only_to_selected_game(self):
        compiler = shutil.which("clang++") or shutil.which("g++")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # The production header uses its neighboring path.h; use an isolated test root.
            shutil.copy(ROOT / "patches/videoout_120hz.hpp", root / "videoout_120hz.hpp")
            (root / "path.h").write_text(f'#define USER_PATCH_PATH "{root.as_posix()}"\n', encoding="utf-8")
            allow = root / "videoout_120hz"
            allow.mkdir()
            (allow / "PPSA38500").touch()
            (allow / "PPSA01490").mkdir()  # A directory is not an enabled game.
            src = root / "test.cpp"
            src.write_text(r'''#include "videoout_120hz.hpp"
int main() {
  return !videoout_120hz_enabled("PPSA38500") ||
         videoout_120hz_enabled("PPSA01490") ||
         videoout_120hz_enabled("PPSA12345") ||
         videoout_120hz_enabled("PPSA38500X") ||
         videoout_120hz_enabled("PPSA../00");
}
''', encoding="utf-8")
            exe = root / "test"
            subprocess.run([compiler, "-std=c++17", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
