"""Check glossary generation without calling any translation service."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import translate_neo as neo


class TranslationTests(unittest.TestCase):
    def test_only_new_strings_leave_the_checkout_and_cached_data_is_reused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ("up", "fork"):
                path = root / sub / "xml"
                path.mkdir(parents=True)
                (path / "old.xml").write_text('<Patch><Metadata Title="Old" Name="Existing"/></Patch>')
            (root / "up/xml/new.xml").write_text(
                '<Patch><Metadata Title="Runner" Name="1920p (PS4 Pro mode)" Note="Use 60 FPS">'
                '<PatchList><Line Value="not-a-display-string"/></PatchList></Metadata></Patch>')
            (root / "titles.json").write_text('{"Runner":"跑者 (Runner)"}', encoding="utf-8")
            def translate(kind, terms, glossary):
                if not terms:
                    return {}
                self.assertEqual((kind, terms), ("Note", ["Use 60 FPS"]))
                return {"Use 60 FPS": "启用 60 FPS"}
            with patch.object(neo, "translate_batch", side_effect=translate):
                self.assertEqual(neo.prepare(root / "up", root / "fork", root), 0)
            with patch.object(neo, "translate_batch", return_value={}) as mock:
                self.assertEqual(neo.prepare(root / "up", root / "fork", root), 0)
                self.assertFalse(any(c.args[1] for c in mock.call_args_list))
            data = json.loads((root / "neo.json").read_text("utf-8"))
            self.assertEqual(data["Name"]["1920p (PS4 Pro mode)"], "1920p（PS4 Pro 模式）")
            self.assertEqual(data["Note"], {"Use 60 FPS": "启用 60 FPS"})

    def test_bad_translation_rejected(self):
        self.assertFalse(neo.valid("Note", "Enable 120 FPS", "启用 30 FPS"))
        self.assertFalse(neo.valid("Title", "Game", "Game"))
        self.assertTrue(neo.valid("Title", "Game", "游戏 (Game)"))
