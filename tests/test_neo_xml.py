"""Offline checks for per-region NeoEnabler entries and release files."""
import hashlib
import json
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_zh_patches as mod


def sample(tid, name, *, mode="", value="1", version="01.04,1.04"):
    root = ET.Element("Patch")
    ET.SubElement(ET.SubElement(root, "TitleID"), "ID").text = tid
    m = ET.SubElement(root, "Metadata", Title="示例", Name=name, AppVer=version, AppElf="eboot.bin")
    if mode:
        m.set("NeoRequires", mode)
    ET.SubElement(ET.SubElement(m, "PatchList"), "Line", Type="bytes", Value=value)
    return ET.tostring(root)


class NeoCatalogTests(unittest.TestCase):
    def test_preserve_existing_translation_and_bytecode(self):
        tid = mod.NIER_ID
        before = sample(tid, "旧名称")
        translated = sample(tid, "新名称")
        merged = mod.merge_neo_xml(tid, before, translated)
        self.assertEqual(ET.fromstring(merged).find("Metadata").get("Name"), "旧名称")
        self.assertEqual(mod.patch_list_signature(ET.fromstring(merged)),
                         mod.patch_list_signature(ET.fromstring(before)))
        self.assertEqual(mod.merge_neo_xml(tid, merged, translated), merged)
        with self.assertRaises(ValueError):
            mod.merge_neo_xml("CUSA04480", before, translated)
        with self.assertRaises(ValueError):
            mod.merge_neo_xml(tid, before, sample(tid, "旧名称", value="2"))

    def test_distinct_120hz_switch(self):
        tid = "CUSA02152"
        extra = sample(tid, "解锁 120 FPS", mode="120hz")
        merged = mod.merge_neo_xml(tid, sample(tid, "解锁 60 FPS"), extra)
        items = ET.fromstring(merged).findall("Metadata")
        self.assertEqual([m.get("NeoRequires") for m in items], [None, "120hz"])
        self.assertEqual(merged, mod.merge_neo_xml(tid, merged, extra))

    def catalog(self, count, omit=None, corrupt=False):
        content = io.BytesIO()
        with ZipFile(content, "w") as zf:
            zf.writestr("repo/xml/original.xml", b"ignored")
            files = dict(mod.PROTECTED)
            files.update({f"CUSA{i:05d}": "01.01" for i in range(count)})
            index = []
            for tid, version in files.items():
                if tid == omit:
                    continue
                data = sample(tid, "测试", version=version, mode="pro")
                sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
                url = f"https://raw.githubusercontent.com/{mod.NEO_REPO}/main/xml-zh/{tid}.xml"
                index.append({"download_url": url, "sha": sha})
                zf.writestr(f"repo/xml-zh/{tid}.xml", data)
            if corrupt:
                index[0]["sha"] = "0"*40
            zf.writestr("repo/assets/xml-zh-index.json", json.dumps(index))
        with patch.object(mod, "http_get", return_value=content.getvalue()), \
                patch.object(mod, "NEO_COMMIT", "a"*40):
            return mod.load_neo_xml()

    def test_catalog_expands_without_editing_a_counter(self):
        with patch.object(mod, "NEO_TREE", ""):
            self.assertEqual(len(self.catalog(190)), 193)
            self.assertEqual(len(self.catalog(5)), 8)
            with self.assertRaisesRegex(ValueError, "中文目录与索引"):
                self.catalog(3, corrupt=True)
            for tid in mod.PROTECTED:
                with self.assertRaisesRegex(ValueError, tid):
                    self.catalog(3, omit=tid)
        with patch.object(mod, "NEO_TREE", "a"*40):
            with self.assertRaisesRegex(ValueError, "巡检版本"):
                self.catalog(3)

    def test_custom_label_wins_when_upstream_adds_identical_code(self):
        newer = sample(mod.NIER_ID, "港版测试", mode="pro")
        out = mod.merge_neo_xml(mod.NIER_ID, sample(mod.NIER_ID, "上游名称"), newer)
        self.assertEqual([m.get("Name") for m in ET.fromstring(out).findall("Metadata")], ["港版测试"])

    def test_export_matches_full_pack(self):
        tid = mod.NIER_ID
        key = f"patches/xml_orbis/{tid}.xml"
        offline = sample(tid, "离线结局", version="mask")
        drake = ET.fromstring(sample(mod.DRAKE_ID, "1440p", mode="pro", version="01.02"))
        ET.SubElement(drake.find("TitleID"), "ID").text = "CUSA02320"
        neo = {tid: sample(tid, "1440p 测试", mode="pro", value="2"),
               mod.DRAKE_ID: ET.tostring(drake)}
        vi = {"01.00": sample(mod.VI_TITLE_ID, "示例")}
        def base(_url, files):
            files[key] = offline
        with TemporaryDirectory() as tmp, patch.object(mod, "DIST_DIR", Path(tmp)), \
                patch.object(mod, "load_zip_into_map", base), \
                patch.object(mod, "load_vi_patches", return_value=vi), \
                patch.object(mod, "load_neo_xml", return_value=neo), \
                patch.object(mod, "translate_batch", return_value={}), \
                patch.dict(mod.os.environ, {"VERIFY_TRANSLATION_API": "false"}):
            mod.build_all()
            with ZipFile(Path(tmp, "patch1-zh.zip")) as z:
                data = z.read(key)
                asian = z.read(f"patches/xml_orbis/{mod.DRAKE_ID}.xml")
                self.assertEqual(Path(tmp, mod.DRAKE_ID + ".xml").read_bytes(), asian)
                self.assertEqual([n.text for n in ET.fromstring(asian).findall("TitleID/ID")], [mod.DRAKE_ID])
                self.assertEqual(ET.fromstring(asian).find("Metadata").get("AppVer"), "01.02")
            self.assertEqual(Path(tmp, tid + ".xml").read_bytes(), data)
            self.assertEqual([m.get("AppVer") for m in ET.fromstring(data).findall("Metadata")],
                             ["mask", "01.04,1.04"])
