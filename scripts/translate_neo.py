"""Prepare a public, data-only glossary for the NeoEnabler XML import."""
import argparse
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from build_zh_patches import TRANS_DIR, load_json, save_json, translate_batch


FIELDS = {"Title": "titles", "Name": "names", "Note": "notes"}


def template(kind, source):
    if kind == "Name":
        m = re.fullmatch(r"(\d+p|Native 4K|4K) \(PS4 Pro mode(, requires 8 GiB enabled)?\)", source)
        if m:
            mode = m[1].replace("Native ", "原生 ")
            return mode + ("（PS4 Pro 模式，需 8 GiB）" if m[2] else "（PS4 Pro 模式）")
    if kind == "Note" and re.fullmatch(r"\d+[x×]\d+", source):
        return "目标分辨率 " + source.replace("x", "×") + "。"
    return ""


def valid(kind, source, value):
    if not isinstance(value, str) or not re.search("[一-鿿]", value):
        return False
    if len(value.encode()) >= (640 if kind == "Note" else 160):
        return False
    if kind == "Title" and source not in value:
        return False
    return not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value) and all(
        n in value for n in re.findall(r"\d+(?:\.\d+)?", source)
    )


def prepare(upstream, fork, directory=TRANS_DIR):
    # Never import code from either checkout. Only public display strings go to the translator.
    known = {k: set() for k in FIELDS}
    needed = {k: set() for k in FIELDS}
    for root, terms in ((fork / "xml", known), (upstream / "xml", needed)):
        files = sorted(root.glob("*.xml"))
        if not files:
            raise ValueError("Missing NeoEnabler source XML")
        for path in files:
            if path.is_symlink() or path.stat().st_size > 16 << 20:
                raise ValueError("Invalid source XML file")
            for m in ET.parse(path).findall("Metadata"):
                for kind in FIELDS:
                    if m.get(kind):
                        terms[kind].add(m.get(kind))

    path = directory / "neo.json"
    cache = load_json(path)
    glossary = load_json(directory / "glossary.json")
    glossary.update({"PS4 Pro mode": "PS4 Pro 模式", "requires 8 GiB enabled": "需 8 GiB",
                     "Native 4K": "原生 4K"})
    missing = 0
    for kind, name in FIELDS.items():
        saved = cache.setdefault(kind, {})
        shared = load_json(directory / (name + ".json"))
        pending = []
        for key in sorted(needed[kind] - known[kind] - saved.keys()):
            candidate = template(kind, key) or shared.get(key)
            if valid(kind, key, candidate):
                saved[key] = candidate
            else:
                pending.append(key)
        result = translate_batch(kind, pending, glossary)
        for key in pending:
            value = result.get(key, "")
            if kind == "Title" and value and key not in value:
                value += f" ({key})"
            if valid(kind, key, value):
                saved[key] = value
            else:
                missing += 1
        print(f"{kind}: {len(saved)} cached, {len(pending)} requested")
    save_json(path, {k: dict(sorted(v.items())) for k, v in cache.items()})
    return missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("upstream", type=Path)
    parser.add_argument("fork", type=Path)
    args = parser.parse_args()
    count = prepare(args.upstream, args.fork)
    if count:
        raise SystemExit(f"{count} 个新词条未完成翻译，下轮重试。请检查翻译服务或补充 translations/neo.json。")
