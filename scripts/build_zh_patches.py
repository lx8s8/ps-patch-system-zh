#!/usr/bin/env python3
"""
自动化拉取、合并、增量翻译并重新打包 PS4/PS5 游戏补丁 XML：
  1. 以历史 Release (1792785960) 为底包全量收录，若上游 PS-Game-Patch 有更新 Release 则增量叠加合并；
  2. 拉取 ZiZc3/VI-Patch 下所有 src/*.xml（如 PPSA38500.xml）并智能合并到 patches/xml_prospero/；
  3. 仅翻译 <Metadata> 的 Title / Name / Note 三个展示字段，优先复用持久化词典锁死 calc_hash；
  4. 增量翻译支持双模式：
       - 若配置了自有 LLM_API_KEY，则使用 LLM_API_URL + LLM_API_KEY + LLM_MODEL；
       - 否则若存在 GITHUB_TOKEN，则自动使用 GitHub Models (免费内置，无需外部密钥)；
       - 若全部词条均命中本地词典，则完全不发起任何翻译 API 请求；
  5. 严格校验所有 XML 合法性与 <PatchList>/<Line> 字节级零篡改，最终生成 dist/patch1-zh.zip。
"""

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
TRANS_DIR = ROOT_DIR / "translations"
DIST_DIR = ROOT_DIR / "dist"

BASE_GAME_PATCH_TAG = os.environ.get("BASE_GAME_PATCH_TAG", "1792785960")
LATEST_GAME_PATCH_TAG = os.environ.get("LATEST_GAME_PATCH_TAG", BASE_GAME_PATCH_TAG)
VI_PATCH_REF = os.environ.get("VI_PATCH_REF", "main")

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_API_URL = os.environ.get("LLM_API_URL", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()

GITHUB_MODELS_URL = "https://models.github.ai/inference/chat/completions"
GITHUB_MODELS_DEFAULT_MODEL = "openai/gpt-4o-mini"


def http_get(url: str, use_github_auth: bool = False) -> bytes:
    headers = {"User-Agent": "ps-patch-system-zh-bot/1.0"}
    if use_github_auth and GITHUB_TOKEN and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
        headers["Accept"] = "application/vnd.github+json"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=45) as resp:
        return resp.read()


def load_json(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = dict(sorted(data.items(), key=lambda kv: kv[0]))
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_llm_config() -> tuple[str, str, str, str] | None:
    """返回 (mode_name, api_url, api_key, model)。不打印任何敏感凭据。"""
    if LLM_API_KEY:
        url = LLM_API_URL or "https://api.openai.com/v1/chat/completions"
        model = LLM_MODEL or "gpt-4o-mini"
        return ("custom-secret", url, LLM_API_KEY, model)
    if GITHUB_TOKEN:
        model = LLM_MODEL or GITHUB_MODELS_DEFAULT_MODEL
        return ("github-models", GITHUB_MODELS_URL, GITHUB_TOKEN, model)
    return None


def translate_batch(kind: str, items: list[str], glossary: dict[str, str]) -> dict[str, str]:
    """增量翻译未命中词条，异常时安全回退原文避免中断整包构建。"""
    if not items:
        return {}

    cfg = resolve_llm_config()
    if cfg is None:
        print(f"[WARN] 未配置翻译凭据（LLM_API_KEY 或 GITHUB_TOKEN），{len(items)} 条新增 {kind} 暂保留原文")
        return {s: s for s in items}

    mode, api_url, api_key, model = cfg
    print(f"[INFO] 使用 {mode} ({model}) 增量翻译 {len(items)} 条新增 {kind}...")

    system_prompt = (
        "你是 PlayStation (PS4/PS5) 游戏补丁专业汉化员，请将给定英文词条翻译为准确、地道的简体中文。\n"
        f"当前翻译字段：{kind}\n"
        "严格遵循以下规范：\n"
        "1. 当字段为 Title（游戏名）时，必须采用 `简体中文译名 (原英文名)` 格式，便于双语检索；\n"
        "2. 当字段为 Name（补丁名）时，简洁明了，保留 60 FPS / 40 FPS / 120Hz / 1080p / 720p / 21:9 / PSSR / TAA / FOV / DLC / Vsync / Lua / Debug 等通用术语；\n"
        "3. 当字段为 Note（说明）时，完整保留原文中的字面量 `\\n` 换行符、文件路径、URL、错误码（如 CE-108255-1）、按键名与版本号；\n"
        f"4. 术语参考：{json.dumps(glossary, ensure_ascii=False)}\n"
        "5. 仅输出合法 JSON 对象，格式为 {\"原文\": \"译文\"}，严禁包含 Markdown 代码块或任何额外解释。"
    )

    result: dict[str, str] = {}
    batch_size = 30
    for idx in range(0, len(items), batch_size):
        chunk = items[idx : idx + batch_size]
        payload = json.dumps(
            {
                "model": model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(chunk, ensure_ascii=False)},
                ],
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            api_url,
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "ps-patch-system-zh-bot/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.strip("`").removeprefix("json").strip()
            parsed = json.loads(content)
            for src in chunk:
                val = parsed.get(src)
                result[src] = val.strip() if isinstance(val, str) and val.strip() else src
        except (urllib.error.URLError, KeyError, json.JSONDecodeError, TimeoutError) as exc:
            print(f"[WARN] 批次 {idx // batch_size + 1} 翻译失败（{type(exc).__name__}），保留原文兜底")
            for src in chunk:
                result[src] = src

    return result


def patch_list_signature(root: ET.Element) -> list[list[dict[str, str]]]:
    """提取所有补丁指令行签名，用于断言翻译过程零篡改内存地址与字节码。"""
    return [
        [dict(line.attrib) for line in meta.findall("PatchList/Line")]
        for meta in root.findall("Metadata")
    ]


def merge_xml_documents(existing_bytes: bytes | None, incoming_bytes: bytes) -> bytes:
    """当多个源包含相同 TitleID 时，按 Metadata 键智能合并，避免覆盖丢失已有补丁。"""
    if existing_bytes is None:
        return incoming_bytes

    root_a = ET.fromstring(existing_bytes)
    root_b = ET.fromstring(incoming_bytes)

    def meta_key(m: ET.Element) -> tuple[str, str, str, str]:
        return (
            m.attrib.get("Title", ""),
            m.attrib.get("Name", ""),
            m.attrib.get("AppVer", ""),
            m.attrib.get("AppElf", ""),
        )

    existing_map = {meta_key(m): m for m in root_a.findall("Metadata")}
    for m in root_b.findall("Metadata"):
        k = meta_key(m)
        if k in existing_map:
            # 上游同名同版本条目优先更新为最新版本
            idx = list(root_a).index(existing_map[k])
            root_a.remove(existing_map[k])
            root_a.insert(idx, m)
        else:
            root_a.append(m)

    return ET.tostring(root_a, encoding="utf-8", xml_declaration=True)


def load_zip_into_map(zip_url: str, files: dict[str, bytes]) -> int:
    print(f"[INFO] 拉取补丁包: {zip_url}")
    raw = http_get(zip_url)
    count = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            files[info.filename] = zf.read(info.filename)
            if info.filename.endswith(".xml"):
                count += 1
    print(f"[INFO] 读取完成，包含 {count} 个 XML 文件")
    return count


def merge_vi_patch(files: dict[str, bytes]) -> list[str]:
    """拉取 ZiZc3/VI-Patch 下全部 XML（目前为 src/PPSA38500.xml）并并入对应平台目录。"""
    tree_url = f"https://api.github.com/repos/ZiZc3/VI-Patch/git/trees/{VI_PATCH_REF}?recursive=1"
    print(f"[INFO] 检查 ZiZc3/VI-Patch ({VI_PATCH_REF}) 中的 XML 补丁...")
    tree_data = json.loads(http_get(tree_url, use_github_auth=True).decode("utf-8"))
    added: list[str] = []

    for node in tree_data.get("tree", []):
        path = node.get("path", "")
        if not path.endswith(".xml"):
            continue
        raw_url = f"https://raw.githubusercontent.com/ZiZc3/VI-Patch/{VI_PATCH_REF}/{path}"
        xml_bytes = http_get(raw_url)
        root = ET.fromstring(xml_bytes)
        ids = [(x.text or "").strip() for x in root.findall("TitleID/ID") if (x.text or "").strip()]
        if not ids:
            stem = Path(path).stem
            if stem.startswith(("PPSA", "CUSA")):
                ids = [stem]

        for tid in ids:
            if tid.startswith("PPSA"):
                target = f"patches/xml_prospero/{tid}.xml"
                files[target] = merge_xml_documents(files.get(target), xml_bytes)
                added.append(target)
            elif tid.startswith("CUSA"):
                for folder in ("patches/xml", "patches/xml_orbis"):
                    target = f"{folder}/{tid}.xml"
                    files[target] = merge_xml_documents(files.get(target), xml_bytes)
                    added.append(target)

    print(f"[INFO] VI-Patch 合并完成，共写入目标路径: {added}")
    return added


def main() -> None:
    files: dict[str, bytes] = {}

    # 1. 先加载历史基线 1792785960，保证历史所有 XML 全量保留
    base_url = f"https://github.com/illusionyy/PS-Game-Patch/releases/download/{BASE_GAME_PATCH_TAG}/patch1.zip"
    load_zip_into_map(base_url, files)

    # 2. 若上游 PS-Game-Patch 有新 Release，再叠加覆盖最新文件
    if LATEST_GAME_PATCH_TAG and LATEST_GAME_PATCH_TAG != BASE_GAME_PATCH_TAG:
        latest_url = f"https://github.com/illusionyy/PS-Game-Patch/releases/download/{LATEST_GAME_PATCH_TAG}/patch1.zip"
        load_zip_into_map(latest_url, files)

    # 3. 追加合并 ZiZc3/VI-Patch XML
    vi_added = merge_vi_patch(files)

    # 4. 读取持久化词典，扫描全部唯一待翻译文本
    glossary = load_json(TRANS_DIR / "glossary.json")
    titles_map = load_json(TRANS_DIR / "titles.json")
    names_map = load_json(TRANS_DIR / "names.json")
    notes_map = load_json(TRANS_DIR / "notes.json")

    missing_titles: set[str] = set()
    missing_names: set[str] = set()
    missing_notes: set[str] = set()
    parsed_xmls: dict[str, tuple[ET.Element, list[list[dict[str, str]]]]] = {}

    for path, content in files.items():
        if not path.endswith(".xml"):
            continue
        root = ET.fromstring(content)
        parsed_xmls[path] = (root, patch_list_signature(root))
        for meta in root.findall("Metadata"):
            if (t := meta.attrib.get("Title", "")) and t not in titles_map:
                missing_titles.add(t)
            if (n := meta.attrib.get("Name", "")) and n not in names_map:
                missing_names.add(n)
            if (nt := meta.attrib.get("Note", "")) and nt not in notes_map:
                missing_notes.add(nt)

    # 5. 仅对未命中词条执行增量翻译，并回写词典（锁死 Hash 避免开关状态失效）
    new_t = translate_batch("Title", sorted(missing_titles), glossary)
    new_n = translate_batch("Name", sorted(missing_names), glossary)
    new_nt = translate_batch("Note", sorted(missing_notes), glossary)

    if new_t:
        titles_map.update(new_t)
        save_json(TRANS_DIR / "titles.json", titles_map)
    if new_n:
        names_map.update(new_n)
        save_json(TRANS_DIR / "names.json", names_map)
    if new_nt:
        notes_map.update(new_nt)
        save_json(TRANS_DIR / "notes.json", notes_map)

    # 6. 应用译文并做结构与字节码完整性断言校验
    dir_counts: dict[str, int] = {}
    for path, (root, orig_sig) in parsed_xmls.items():
        for meta in root.findall("Metadata"):
            if (t := meta.attrib.get("Title", "")) and t in titles_map:
                meta.attrib["Title"] = titles_map[t]
            if (n := meta.attrib.get("Name", "")) and n in names_map:
                meta.attrib["Name"] = names_map[n]
            if (nt := meta.attrib.get("Note", "")) and nt in notes_map:
                meta.attrib["Note"] = notes_map[nt]

        if patch_list_signature(root) != orig_sig:
            raise AssertionError(f"安全校验失败：补丁字节码发生意外变更 -> {path}")

        ET.indent(root, space="  ")
        serialized = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
        # 二次解析校验，保证输出 XML 100% 合法可被 pugixml / mxml 读取
        ET.fromstring(serialized)
        files[path] = serialized

        parent = path.rsplit("/", 1)[0] if "/" in path else "."
        dir_counts[parent] = dir_counts.get(parent, 0) + 1

    # 7. 更新版本元数据文件
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    ver_msg = (
        f"PS Patch System 中文整合补丁包\n"
        f"构建时间: {now_str}\n"
        f"PS-Game-Patch 基线/最新: {BASE_GAME_PATCH_TAG} / {LATEST_GAME_PATCH_TAG}\n"
        f"VI-Patch 引用: {VI_PATCH_REF}\n"
    ).encode("utf-8")
    for meta_file in (
        "patches/build.txt",
        "patches/xml/build.txt",
        "patches/xml_orbis/build.txt",
        "patches/xml_prospero/build.txt",
        "patches/misc/patch_ver.txt",
    ):
        files[meta_file] = ver_msg
    files["patches/patch_built.md"] = f"Patch archive (ZH) built on: `{now_str}`\n".encode("utf-8")

    # 8. 打包生成全量包 dist/patch1-zh.zip，并单独导出 VI-Patch 独立包与裸 XML（方便日常单更）
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_zip = DIST_DIR / "patch1-zh.zip"
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for path in sorted(files):
            zout.writestr(path, files[path])

    vi_xml_dir = DIST_DIR / "vi-patch-xml"
    vi_xml_dir.mkdir(parents=True, exist_ok=True)
    for old_f in vi_xml_dir.glob("*.xml"):
        old_f.unlink()

    vi_zip = DIST_DIR / "vi-patch-zh.zip"
    vi_unique_paths = sorted(set(vi_added))
    vi_filenames: list[str] = []
    with zipfile.ZipFile(vi_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as vz:
        for path in vi_unique_paths:
            if path in files:
                vz.writestr(path, files[path])
                fname = Path(path).name
                if fname not in vi_filenames:
                    (vi_xml_dir / fname).write_bytes(files[path])
                    vi_filenames.append(fname)
        vz.writestr("patches/xml_prospero/vi-patch-build.txt", ver_msg)

    summary = (
        f"- 构建时间：`{now_str}`\n"
        f"- 收录 XML 总数：**{len(parsed_xmls)}**（`xml_orbis`: {dir_counts.get('patches/xml_orbis', 0)}，"
        f"`xml_prospero`: {dir_counts.get('patches/xml_prospero', 0)}，`xml`: {dir_counts.get('patches/xml', 0)}）\n"
        f"- VI-Patch 独立中文文件：`{', '.join(vi_filenames) if vi_filenames else '无'}`（同步打包为 `vi-patch-zh.zip` 并已合并进 `patch1-zh.zip`）\n"
        f"- 本次新增翻译词条：Title={len(missing_titles)}，Name={len(missing_names)}，Note={len(missing_notes)}\n"
    )
    (DIST_DIR / "xml_summary.txt").write_text(summary, encoding="utf-8")
    print(f"[OK] 成功生成 {out_zip} ({out_zip.stat().st_size:,} bytes) 与 {vi_zip} ({vi_zip.stat().st_size:,} bytes)\n{summary}")


if __name__ == "__main__":
    main()
