#!/usr/bin/env python3
"""VI-Patch 上游结构变动与多格式兼容性的离线单元测试。"""

import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock
import urllib.error
import xml.etree.ElementTree as ET
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import build_zh_patches as mod  # noqa: E402


def make_patch_xml(
    title_ids: list[str],
    entries: list[tuple[str, str, str]],
) -> bytes:
    """构造测试用补丁 XML，entries 为 (Name, AppVer, ByteValue) 列表。"""
    root = ET.Element("Patch")
    tid_node = ET.SubElement(root, "TitleID")
    for tid in title_ids:
        n = ET.SubElement(tid_node, "ID")
        n.text = tid
    for name, app_ver, val in entries:
        attrs = {
            "Title": "Grand Theft Auto VI",
            "Name": name,
            "Note": f"Note for {name}",
            "Author": "ZiZc3",
            "PatchVer": "1.0",
            "AppElf": "eboot.bin",
        }
        if app_ver is not None:
            attrs["AppVer"] = app_ver
        meta = ET.SubElement(root, "Metadata", attrs)
        plist = ET.SubElement(meta, "PatchList")
        ET.SubElement(plist, "Line", {"Type": "bytes", "Address": "0x01000000", "Value": val})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class ViPatchCompatTests(unittest.TestCase):
    def test_windows_backslash_and_macos_junk_in_zip(self) -> None:
        xml_1 = make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")])
        xml_2 = make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.002", "9090")])
        raw_zip = make_zip(
            {
                r"01.002.001\PPSA38500.xml": xml_1,
                r"01.002.002\PPSA38500.xml": xml_2,
                "__MACOSX/01.002.001/._PPSA38500.xml": b"not-xml",
                "README.txt": b"hello",
            }
        )
        source = {
            "kind": "release_assets",
            "assets": [{"name": "PPSA38500-XML.zip", "url": "https://example.test/a.zip", "kind": "zip"}],
        }
        with mock.patch.object(mod, "http_get", return_value=raw_zip):
            patches = mod.load_vi_patches_from_source(source)

        self.assertEqual(sorted(patches), ["01.002.001", "01.002.002"])
        self.assertEqual(
            ET.fromstring(patches["01.002.002"]).find("Metadata").attrib["AppVer"],
            "01.002.002",
        )

    def test_renamed_xml_and_multi_version_single_file_and_mask(self) -> None:
        merged_xml = make_patch_xml(
            ["PPSA38500", "PPSA38501"],
            [
                ("60 FPS", "01.002.001", "1111"),
                ("60 FPS", "v01.002.002", "2222"),
                ("Universal Fix", "mask", "3333"),
            ],
        )
        other_game_xml = make_patch_xml(["CUSA00001"], [("Other", "01.00", "aaaa")])
        raw_zip = make_zip(
            {
                "VI-Patch/GTA6-AllVersions.xml": merged_xml,
                "VI-Patch/other-game.xml": other_game_xml,
                "VI-Patch/config.xml": b"<Config><Key>1</Key></Config>",
            }
        )
        source = {
            "kind": "release_assets",
            "assets": [{"name": "VI-Patch-Bundle.zip", "url": "https://example.test/b.zip", "kind": "zip"}],
        }
        with mock.patch.object(mod, "http_get", return_value=raw_zip):
            patches = mod.load_vi_patches_from_source(source)

        self.assertEqual(sorted(patches), ["01.002.001", "01.002.002"])
        root_2 = ET.fromstring(patches["01.002.002"])
        # 多地区 TitleID 完整保留，v 前缀标准化为 01.002.002，且 mask 补丁自动并入单版本文档
        self.assertEqual([n.text for n in root_2.findall("TitleID/ID")], ["PPSA38500", "PPSA38501"])
        names_2 = [m.attrib["Name"] for m in root_2.findall("Metadata")]
        vers_2 = [m.attrib["AppVer"] for m in root_2.findall("Metadata")]
        self.assertEqual(names_2, ["60 FPS", "Universal Fix"])
        self.assertEqual(vers_2, ["01.002.002", "mask"])

        # 合并为多版本总 XML 时，mask 条目应自动去重，不重复出现
        combined = ET.fromstring(mod.combine_vi_documents([patches["01.002.001"], patches["01.002.002"]]))
        mask_entries = [m for m in combined.findall("Metadata") if m.attrib["AppVer"] == "mask"]
        self.assertEqual(len(mask_entries), 1)
        self.assertEqual(len(combined.findall("Metadata")), 3)

    def test_nested_zip_and_duplicate_dedup(self) -> None:
        xml_1 = make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")])
        xml_2 = make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.002", "9090")])
        inner_zip = make_zip({"PPSA38500.xml": xml_2})
        outer_zip = make_zip(
            {
                "PPSA38500-01.002.001.xml": xml_1,
                "duplicate/PPSA38500.xml": xml_1,
                "01.002.002.zip": inner_zip,
            }
        )
        source = {
            "kind": "release_assets",
            "assets": [{"name": "PPSA38500-XML.zip", "url": "https://example.test/c.zip", "kind": "zip"}],
        }
        with mock.patch.object(mod, "http_get", return_value=outer_zip):
            patches = mod.load_vi_patches_from_source(source)

        self.assertEqual(sorted(patches), ["01.002.001", "01.002.002"])
        self.assertEqual(len(ET.fromstring(patches["01.002.001"]).findall("Metadata")), 1)

    def test_select_release_assets_tiers_and_fingerprint(self) -> None:
        # 1. 标准 PPSA38500-XML.zip：保持纯数字 ID 指纹与历史 state/upstream.json 一致
        rel_std = {
            "assets": [
                {"id": 1, "name": "icons.json", "state": "uploaded", "browser_download_url": "https://x/icons.json"},
                {"id": 842028045, "name": "PPSA38500-XML.zip", "state": "uploaded", "browser_download_url": "https://x/PPSA38500-XML.zip"},
                {"id": 2, "name": "vi-patch.elf", "state": "uploaded", "browser_download_url": "https://x/vi-patch.elf"},
            ]
        }
        primary, fallbacks, weak = mod.select_vi_release_assets(rel_std)
        self.assertFalse(weak)
        self.assertEqual([a["name"] for a in primary], ["PPSA38500-XML.zip"])
        self.assertEqual(fallbacks, [])
        self.assertEqual(mod.build_vi_asset_fingerprint("release_assets", primary), "842028045")

        # 2. 多个裸 XML 附件
        rel_raw = {
            "assets": [
                {"id": 200, "name": "PPSA38500-01.002.002.xml", "state": "uploaded", "browser_download_url": "https://x/2.xml"},
                {"id": 100, "name": "PPSA38500-01.002.001.xml", "state": "uploaded", "browser_download_url": "https://x/1.xml"},
            ]
        }
        primary, _, weak = mod.select_vi_release_assets(rel_raw)
        self.assertFalse(weak)
        self.assertEqual([a["name"] for a in primary], ["PPSA38500-01.002.001.xml", "PPSA38500-01.002.002.xml"])
        self.assertEqual(mod.build_vi_asset_fingerprint("release_assets", primary), "100,200")

        # 3. 陌生名称 ZIP 标记为弱匹配
        rel_other = {
            "assets": [
                {"id": 300, "name": "radio-samples.zip", "state": "uploaded", "browser_download_url": "https://x/radio.zip"},
            ]
        }
        primary, _, weak = mod.select_vi_release_assets(rel_other)
        self.assertTrue(weak)
        self.assertEqual([a["name"] for a in primary], ["radio-samples.zip"])

    def test_resolve_payload_only_release_prefers_full_recent_release_over_partial_repo(self) -> None:
        latest_rel = {
            "tag_name": "v1.9.6",
            "published_at": "2026-12-01T00:00:00Z",
            "assets": [
                {"id": 900, "name": "vi-patch.elf", "state": "uploaded", "browser_download_url": "https://x/vi-patch.elf"},
                {"id": 901, "name": "radio-samples.zip", "state": "uploaded", "browser_download_url": "https://x/radio.zip"},
            ],
        }
        recent_source = {
            "vi_tag": "v1.9.5",
            "vi_asset_id": "842028045",
            "kind": "release_assets",
            "assets": [{"id": "842028045", "name": "PPSA38500-XML.zip", "url": "https://x/old.zip", "kind": "zip"}],
            "fallback_assets": [],
            "description": "回退历史 Release v1.9.5",
        }
        repo_files = [
            {"id": "abc", "sha": "abcdef1234567890", "path": "src/PPSA38500.xml", "name": "src/PPSA38500.xml", "url": "https://x/repo.xml", "kind": "xml"}
        ]
        radio_zip = make_zip({"sample.mp3": b"ID3"})
        repo_xml = make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")])
        old_zip = make_zip(
            {
                "01.002.001/PPSA38500.xml": make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")]),
                "01.002.002/PPSA38500.xml": make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.002", "9090")]),
            }
        )

        def fake_http_get(url: str, **_kwargs):
            return {"https://x/radio.zip": radio_zip, "https://x/repo.xml": repo_xml, "https://x/old.zip": old_zip}[url]

        with (
            mock.patch.object(mod, "fetch_vi_release", return_value=latest_rel),
            mock.patch.object(mod, "find_vi_repo_xml_sources", return_value=repo_files),
            mock.patch.object(mod, "find_recent_release_with_xml", return_value=recent_source),
            mock.patch.object(mod, "http_get", side_effect=fake_http_get),
        ):
            resolved = mod.resolve_vi_source("latest", log_stream=io.StringIO())

        self.assertEqual(resolved["vi_tag"], "v1.9.5")
        self.assertEqual(resolved["vi_asset_id"], "842028045")

    def test_resolve_switches_to_repo_when_repo_covers_all_versions(self) -> None:
        latest_rel = {"tag_name": "v2.0.0", "published_at": "2026-12-01T00:00:00Z", "assets": []}
        recent_source = {
            "vi_tag": "v1.9.5",
            "vi_asset_id": "842028045",
            "kind": "release_assets",
            "assets": [{"id": "842028045", "name": "PPSA38500-XML.zip", "url": "https://x/old.zip", "kind": "zip"}],
            "fallback_assets": [],
            "description": "回退历史 Release v1.9.5",
        }
        repo_files = [
            {"id": "abc", "sha": "abcdef1234567890", "path": "xml/PPSA38500.xml", "name": "xml/PPSA38500.xml", "url": "https://x/repo.xml", "kind": "xml"}
        ]
        repo_xml = make_patch_xml(
            ["PPSA38500"],
            [("60 FPS", "01.002.001", "9090"), ("60 FPS", "01.002.002", "9090"), ("60 FPS", "01.003.000", "9090")],
        )
        old_zip = make_zip(
            {
                "01.002.001/PPSA38500.xml": make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")]),
                "01.002.002/PPSA38500.xml": make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.002", "9090")]),
            }
        )

        def fake_http_get(url: str, **_kwargs):
            return {"https://x/repo.xml": repo_xml, "https://x/old.zip": old_zip}[url]

        with (
            mock.patch.object(mod, "fetch_vi_release", return_value=latest_rel),
            mock.patch.object(mod, "find_vi_repo_xml_sources", return_value=repo_files),
            mock.patch.object(mod, "find_recent_release_with_xml", return_value=recent_source),
            mock.patch.object(mod, "http_get", side_effect=fake_http_get),
        ):
            resolved = mod.resolve_vi_source("latest", log_stream=io.StringIO())

        self.assertEqual(resolved["vi_tag"], "v2.0.0")
        self.assertEqual(resolved["kind"], "repo_files")
        self.assertTrue(resolved["vi_asset_id"].startswith("repo:"))

    def test_stale_source_json_recovers_by_live_resolve(self) -> None:
        stale = json.dumps(
            {
                "vi_tag": "v1.9.5",
                "kind": "release_assets",
                "assets": [{"name": "PPSA38500-XML.zip", "url": "https://x/stale.zip", "kind": "zip"}],
            }
        )
        fresh = {
            "vi_tag": "v1.9.5",
            "vi_asset_id": "999",
            "kind": "release_assets",
            "assets": [{"name": "PPSA38500-XML.zip", "url": "https://x/fresh.zip", "kind": "zip"}],
            "description": "fresh",
        }
        fresh_zip = make_zip({"01.002.001/PPSA38500.xml": make_patch_xml(["PPSA38500"], [("60 FPS", "01.002.001", "9090")])})

        def fake_http_get(url: str, **_kwargs):
            if url == "https://x/stale.zip":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return fresh_zip

        with (
            mock.patch.object(mod, "VI_PATCH_SOURCE_JSON", stale),
            mock.patch.object(mod, "resolve_vi_source", return_value=fresh),
            mock.patch.object(mod, "http_get", side_effect=fake_http_get),
        ):
            patches = mod.load_vi_patches()

        self.assertEqual(list(patches.keys()), ["01.002.001"])


if __name__ == "__main__":
    unittest.main()
