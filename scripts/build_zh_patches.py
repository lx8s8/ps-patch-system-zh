#!/usr/bin/env python3
"""
自动化拉取、合并、增量翻译并重新打包 PS4/PS5 游戏补丁 XML：
  1. 以历史 Release (1792785960) 为底包全量收录，若上游 PS-Game-Patch 有更新 Release 则增量叠加合并；
  2. 自动探测并拉取 VI-Patch 上游的 XML 补丁（兼容改名 ZIP、单/多裸 XML、嵌套 ZIP、Windows 反斜杠路径、
     合并多版本单 XML 以及最新 Release 未附带 XML 时的智能回退），独立包收录全部版本，全量包集成最新版；
  3. 仅翻译 <Metadata> 的 Title / Name / Note 三个展示字段，优先复用持久化词典锁死 calc_hash；
  4. 增量翻译使用 LLM_API_URL、LLM_API_KEY 和 LLM_MODEL，仅请求未命中词典的词条；
  5. 严格校验所有 XML 合法性与 <PatchList>/<Line> 字节级零篡改，最终生成 dist/patch1-zh.zip。
"""

import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import http.client
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time
from typing import Any, TextIO
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
TRANS_DIR = ROOT_DIR / "translations"
DIST_DIR = ROOT_DIR / "dist"

BASE_GAME_PATCH_TAG = os.environ.get("BASE_GAME_PATCH_TAG", "1792785960")
LATEST_GAME_PATCH_TAG = os.environ.get("LATEST_GAME_PATCH_TAG", BASE_GAME_PATCH_TAG)
VI_PATCH_REPO = os.environ.get("VI_PATCH_REPO", "ZiZc3/VI-Patch").strip() or "ZiZc3/VI-Patch"
VI_PATCH_TAG = os.environ.get("VI_PATCH_TAG", "latest").strip() or "latest"
VI_PATCH_SOURCE_JSON = os.environ.get("VI_PATCH_SOURCE_JSON", "").strip()
VI_TITLE_ID = "PPSA38500"
VI_XML_FILENAME = f"{VI_TITLE_ID}.xml"
NIER_ID = "CUSA06592"
DRAKE_ID = "CUSA01399"
STANDALONE_IDS = (NIER_ID, DRAKE_ID)
NEO_REPO = "lx8s8/NeoEnabler-zh"
NEO_COMMIT = os.environ.get("NEO_COMMIT", "")
NEO_TREE = os.environ.get("NEO_TREE", "")
PROTECTED = {"CUSA03023": "01.10", NIER_ID: "01.04", DRAKE_ID: "01.02"}
VI_VERSION_PATTERN = re.compile(r"^[0-9]+(?:\.[0-9]+)+$")
VI_PATH_VERSION_PATTERN = re.compile(r"(?:^|[^0-9])v?([0-9]+(?:\.[0-9]+)+)(?:[^0-9]|$)", re.IGNORECASE)
MAX_NESTED_ZIP_DEPTH = 2
MAX_ZIP_ENTRY_BYTES = 50 * 1024 * 1024

LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_API_URL = os.environ.get("LLM_API_URL", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()


def log(message: str, *, stream: TextIO = sys.stdout) -> None:
    print(message, file=stream, flush=True)


def github_auth_token() -> str:
    return (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()


def http_get(url: str, *, accept: str | None = None, retries: int = 2) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    is_github_api = parsed.hostname == "api.github.com"
    headers = {"User-Agent": "ps-patch-system-zh-bot/1.0"}
    if accept:
        headers["Accept"] = accept
    elif is_github_api:
        headers["Accept"] = "application/vnd.github+json"

    token = github_auth_token() if is_github_api else ""
    last_exc: Exception | None = None

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers)
        if token:
            # 使用非重定向请求头，避免 302 跳转时向外部域名透传凭据
            req.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in {429, 500, 502, 503, 504} and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (OSError, http.client.HTTPException) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise

    assert last_exc is not None
    raise last_exc


def github_api_get(path: str) -> Any:
    url = f"https://api.github.com/{path.lstrip('/')}"
    return json.loads(http_get(url, accept="application/vnd.github+json").decode("utf-8"))


def load_json(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = dict(sorted(data.items(), key=lambda kv: kv[0]))
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def normalize_archive_path(raw_name: str) -> PurePosixPath:
    """将压缩包内的 Windows 反斜杠和冗余前缀统一规范为 POSIX 相对路径。"""
    cleaned = raw_name.replace("\\", "/").lstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return PurePosixPath(cleaned)


def is_ignored_archive_entry(raw_name: str, path: PurePosixPath, is_dir: bool) -> bool:
    if is_dir or not path.parts or raw_name.endswith(("/", "\\")):
        return True
    if any(part == "__MACOSX" for part in path.parts):
        return True
    if path.name.startswith("._"):
        return True
    return False


def normalize_version_str(raw: str | None) -> str:
    """标准化游戏版本号（去除首尾空白与可选前导 v/V），非标准数字版本返回空字符串。"""
    if not raw:
        return ""
    candidate = raw.strip()
    if candidate.startswith(("v", "V")):
        candidate = candidate[1:].strip()
    if VI_VERSION_PATTERN.fullmatch(candidate):
        return candidate
    return ""


def extract_version_from_path(path: PurePosixPath | None) -> str:
    """尝试从父目录名或文件名中提取版本号（兼容 01.002.001、v01.002.001、PPSA38500-01.002.001.xml）。"""
    if path is None:
        return ""
    # 优先检查从里往外的父目录名
    for part in reversed(path.parts[:-1]):
        if ver := normalize_version_str(part):
            return ver
        if match := VI_PATH_VERSION_PATTERN.search(part):
            return match.group(1)
    # 其次检查文件名（去掉扩展名）
    stem = path.stem
    if ver := normalize_version_str(stem):
        return ver
    if match := VI_PATH_VERSION_PATTERN.search(stem):
        return match.group(1)
    return ""


def version_sort_key(version: str) -> tuple[int, tuple[int, ...], str]:
    if VI_VERSION_PATTERN.fullmatch(version):
        return (1, tuple(int(part) for part in version.split(".")), version)
    return (0, (), version)


def translate_batch(kind: str, items: list[str], glossary: dict[str, str]) -> dict[str, str]:
    """仅返回模型提供的有效译文，其他词条留待下次打包重试。"""
    if not items:
        return {}

    if not all((LLM_API_URL, LLM_API_KEY, LLM_MODEL)):
        log(f"[WARN] 请配置 LLM_API_URL、LLM_API_KEY 和 LLM_MODEL，{len(items)} 条 {kind} 暂保留原文")
        return {}

    try:
        endpoint = urllib.parse.urlsplit(LLM_API_URL)
    except ValueError:
        endpoint = None
    if (
        endpoint is None
        or endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username is not None
    ):
        log(f"[WARN] LLM_API_URL 必须是有效的 HTTPS 接口地址，{len(items)} 条 {kind} 暂保留原文")
        return {}

    log(f"[INFO] 请求模型 API 翻译 {len(items)} 条 {kind}")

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
                "model": LLM_MODEL,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(chunk, ensure_ascii=False)},
                ],
            }
        ).encode("utf-8")

        batch_number = idx // batch_size + 1
        try:
            req = urllib.request.Request(
                LLM_API_URL,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "ps-patch-system-zh-bot/1.0",
                },
            )
            req.add_unredirected_header("Authorization", f"Bearer {LLM_API_KEY}")
            with urllib.request.urlopen(req, timeout=120) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("模型回复缺少文本")
            content = content.strip()
            if content.startswith("```"):
                content = content.strip("`").removeprefix("json").strip()
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("模型回复缺少 JSON 对象")
            for src in chunk:
                val = parsed.get(src)
                if isinstance(val, str) and val.strip():
                    result[src] = val.strip()
        except urllib.error.HTTPError as exc:
            log(f"[WARN] {kind} 批次 {batch_number} 翻译失败（HTTP {exc.code}），暂保留原文")
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError) as exc:
            log(f"[WARN] {kind} 批次 {batch_number} 翻译失败（{type(exc).__name__}），暂保留原文")

    return result


def metadata_dedup_key(meta: ET.Element) -> tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]:
    """构造单条 <Metadata> 的唯一签名，用于多文件归并时安全去重。"""
    lines_sig = tuple(
        tuple(sorted(line.attrib.items())) for line in meta.findall("PatchList/Line")
    )
    return (
        meta.attrib.get("Name", ""),
        meta.attrib.get("AppVer", ""),
        meta.attrib.get("AppElf", ""),
        lines_sig,
    )


def patch_list_signature(root: ET.Element) -> list[list[dict[str, str]]]:
    """提取所有补丁指令行签名，用于断言翻译过程零篡改内存地址与字节码。"""
    return [
        [dict(line.attrib) for line in meta.findall("PatchList/Line")]
        for meta in root.findall("Metadata")
    ]


def load_zip_into_map(zip_url: str, files: dict[str, bytes]) -> int:
    log(f"[INFO] 拉取补丁包: {zip_url}")
    raw = http_get(zip_url)
    count = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for info in zf.infolist():
            norm_path = normalize_archive_path(info.filename)
            if is_ignored_archive_entry(info.filename, norm_path, info.is_dir()):
                continue
            key = norm_path.as_posix()
            files[key] = zf.read(info.filename)
            if key.casefold().endswith(".xml"):
                count += 1
    log(f"[INFO] 读取完成，包含 {count} 个 XML 文件")
    return count


def serialize_patch_document(title_ids: list[str], metadatas: list[ET.Element]) -> bytes:
    """将 TitleID 与按顺序去重后的 Metadata 列表组装为标准 XML 字节流。"""
    root = ET.Element("Patch")
    title_node = ET.SubElement(root, "TitleID")
    for tid in title_ids:
        id_node = ET.SubElement(title_node, "ID")
        id_node.text = tid
    for meta in metadatas:
        root.append(copy.deepcopy(meta))
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def _add_unique_title_ids(target: list[str], new_ids: list[str]) -> None:
    for tid in new_ids:
        if tid and tid not in target:
            target.append(tid)


def _add_unique_metadata(
    bucket: list[ET.Element],
    seen: set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]],
    meta: ET.Element,
) -> None:
    key = metadata_dedup_key(meta)
    if key in seen:
        return
    seen.add(key)
    bucket.append(copy.deepcopy(meta))


def extract_vi_patches_from_xml(
    content: bytes,
    source_label: str,
    path: PurePosixPath | None,
    version_buckets: dict[str, list[ET.Element]],
    version_seen: dict[str, set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]]],
    mask_bucket: list[ET.Element],
    mask_seen: set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]],
    title_ids_by_version: dict[str, list[str]],
    global_title_ids: list[str],
    errors: list[str],
    *,
    log_stream: TextIO = sys.stdout,
) -> int:
    """解析单份 XML，提取包含 PPSA38500 的补丁并按 AppVer 归入各版本集合。"""
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        errors.append(f"{source_label}: XML 解析失败 ({exc})")
        return 0

    if root.tag != "Patch":
        log(f"[INFO] 跳过非补丁根节点 XML: {source_label} (root=<{root.tag}>)", stream=log_stream)
        return 0

    raw_title_ids = [(node.text or "").strip() for node in root.findall("TitleID/ID")]
    title_ids = [tid for tid in dict.fromkeys(raw_title_ids) if tid]
    if VI_TITLE_ID not in title_ids:
        log(f"[INFO] 跳过非 {VI_TITLE_ID} XML: {source_label} (TitleID={title_ids})", stream=log_stream)
        return 0

    metadatas = root.findall("Metadata")
    if not metadatas:
        errors.append(f"{source_label}: 包含 {VI_TITLE_ID} 但缺少 <Metadata> 条目")
        return 0

    path_version = extract_version_from_path(path)
    doc_versions: set[str] = set()
    added_count = 0

    for meta in metadatas:
        raw_ver = (meta.attrib.get("AppVer") or "").strip()
        norm_ver = normalize_version_str(raw_ver)

        if norm_ver:
            doc_versions.add(norm_ver)
            target_meta = meta
            if raw_ver != norm_ver:
                target_meta = copy.deepcopy(meta)
                target_meta.attrib["AppVer"] = norm_ver
            bucket = version_buckets.setdefault(norm_ver, [])
            seen = version_seen.setdefault(norm_ver, set())
            _add_unique_metadata(bucket, seen, target_meta)
            _add_unique_title_ids(title_ids_by_version.setdefault(norm_ver, []), title_ids)
            _add_unique_title_ids(global_title_ids, title_ids)
            added_count += 1
        elif raw_ver.casefold() == "mask":
            _add_unique_metadata(mask_bucket, mask_seen, meta)
            _add_unique_title_ids(global_title_ids, title_ids)
            added_count += 1
        elif not raw_ver and path_version:
            # 极少数上游 XML 省略 AppVer 但目录/文件名指明了游戏版本时，自动补齐
            patched_meta = copy.deepcopy(meta)
            patched_meta.attrib["AppVer"] = path_version
            doc_versions.add(path_version)
            bucket = version_buckets.setdefault(path_version, [])
            seen = version_seen.setdefault(path_version, set())
            _add_unique_metadata(bucket, seen, patched_meta)
            _add_unique_title_ids(title_ids_by_version.setdefault(path_version, []), title_ids)
            _add_unique_title_ids(global_title_ids, title_ids)
            added_count += 1
        else:
            errors.append(f"{source_label}: <Metadata Name={meta.attrib.get('Name', '')!r}> 缺少有效 AppVer ({raw_ver!r})")

    # 仅在单版本 XML 且路径中出现与 AppVer 不同的版本目录时记录告警，避免因目录改名误中断构建
    if len(doc_versions) == 1 and path_version:
        only_ver = next(iter(doc_versions))
        if path_version != only_ver:
            log(
                f"[WARN] VI-Patch 路径版本 ({path_version}) 与 XML AppVer ({only_ver}) 不一致，以 AppVer 为准: {source_label}",
                stream=log_stream,
            )

    return added_count


def extract_vi_patches_from_zip(
    raw: bytes,
    source_label: str,
    version_buckets: dict[str, list[ET.Element]],
    version_seen: dict[str, set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]]],
    mask_bucket: list[ET.Element],
    mask_seen: set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]],
    title_ids_by_version: dict[str, list[str]],
    global_title_ids: list[str],
    scanned_entries: list[str],
    errors: list[str],
    *,
    depth: int = 0,
    log_stream: TextIO = sys.stdout,
) -> int:
    """递归扫描 ZIP 压缩包（兼容 Windows 反斜杠、任意 XML 文件名与嵌套 ZIP）。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        errors.append(f"{source_label}: 无效的 ZIP 文件 ({exc})")
        return 0

    added_total = 0
    with zf:
        for entry in zf.infolist():
            norm_path = normalize_archive_path(entry.filename)
            if is_ignored_archive_entry(entry.filename, norm_path, entry.is_dir()):
                continue

            entry_label = f"{source_label}!/{norm_path.as_posix()}"
            scanned_entries.append(entry_label)
            suffix = norm_path.suffix.casefold()

            if suffix == ".xml":
                if entry.file_size > MAX_ZIP_ENTRY_BYTES:
                    errors.append(f"{entry_label}: 文件过大 ({entry.file_size} bytes)，已跳过")
                    continue
                added_total += extract_vi_patches_from_xml(
                    zf.read(entry),
                    entry_label,
                    norm_path,
                    version_buckets,
                    version_seen,
                    mask_bucket,
                    mask_seen,
                    title_ids_by_version,
                    global_title_ids,
                    errors,
                    log_stream=log_stream,
                )
            elif suffix == ".zip" and depth < MAX_NESTED_ZIP_DEPTH:
                if entry.file_size > MAX_ZIP_ENTRY_BYTES:
                    errors.append(f"{entry_label}: 嵌套 ZIP 过大 ({entry.file_size} bytes)，已跳过")
                    continue
                added_total += extract_vi_patches_from_zip(
                    zf.read(entry),
                    entry_label,
                    version_buckets,
                    version_seen,
                    mask_bucket,
                    mask_seen,
                    title_ids_by_version,
                    global_title_ids,
                    scanned_entries,
                    errors,
                    depth=depth + 1,
                    log_stream=log_stream,
                )
    return added_total


def finalize_vi_patch_map(
    version_buckets: dict[str, list[ET.Element]],
    version_seen: dict[str, set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]]],
    mask_bucket: list[ET.Element],
    title_ids_by_version: dict[str, list[str]],
    global_title_ids: list[str],
) -> dict[str, bytes]:
    """将解析收集到的各版本补丁汇总为 `{version: xml_bytes}` 字典。"""
    patches: dict[str, bytes] = {}
    if version_buckets:
        for ver in sorted(version_buckets, key=version_sort_key):
            metas = list(version_buckets[ver])
            seen = set(version_seen.get(ver, set()))
            # 若存在通配 AppVer="mask" 的条目，同步附加到每个具体版本的独立 XML 中
            for mask_meta in mask_bucket:
                _add_unique_metadata(metas, seen, mask_meta)
            tids = list(title_ids_by_version.get(ver) or global_title_ids or [VI_TITLE_ID])
            patches[ver] = serialize_patch_document(tids, metas)
    elif mask_bucket:
        tids = list(global_title_ids or [VI_TITLE_ID])
        patches["mask"] = serialize_patch_document(tids, mask_bucket)
    return patches


def select_vi_release_assets(release: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """
    从 Release 附件中智能筛选 XML 补丁相关附件：
      返回 (主选附件列表, 备选附件列表, 是否为弱匹配)。
    分级优先级（兼容历史与未来各种上游改名）：
      1. 名称含 PPSA38500 的 .zip 附件（如 PPSA38500-XML.zip）
      2. 名称含 xml 或 vi-patch 的 .zip 附件（如 VI-Patch-XML.zip、VI-Patch-v1.3.zip）
      3. 所有 .xml 附件（如单文件 PPSA38500.xml 或多文件 PPSA38500-01.002.001.xml）
      4. 其余任意 .zip 附件（弱匹配，调用方会先校验包内确实含 PPSA38500 XML）
    """
    uploaded: list[dict[str, Any]] = []
    for asset in release.get("assets") or []:
        state = asset.get("state")
        if state is not None and state != "uploaded":
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name or not url:
            continue
        lower = name.casefold()
        if not (lower.endswith(".zip") or lower.endswith(".xml")):
            continue
        uploaded.append(
            {
                "id": str(asset.get("id") or ""),
                "name": name,
                "url": url,
                "kind": "zip" if lower.endswith(".zip") else "xml",
            }
        )

    if not uploaded:
        return [], [], False

    uploaded.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    tid_lower = VI_TITLE_ID.casefold()

    tier1 = [a for a in uploaded if a["kind"] == "zip" and tid_lower in a["name"].casefold()]
    tier2 = [
        a
        for a in uploaded
        if a["kind"] == "zip"
        and a not in tier1
        and ("xml" in a["name"].casefold() or "vi-patch" in a["name"].casefold())
    ]
    tier3_tid_xml = [a for a in uploaded if a["kind"] == "xml" and tid_lower in a["name"].casefold()]
    tier3_all_xml = [a for a in uploaded if a["kind"] == "xml"]
    tier4_other_zip = [a for a in uploaded if a["kind"] == "zip" and a not in tier1 and a not in tier2]

    weak_match = False
    if tier1:
        primary = tier1
    elif tier2:
        primary = tier2
    elif tier3_tid_xml:
        primary = tier3_tid_xml
    elif tier3_all_xml:
        primary = tier3_all_xml
    else:
        primary = tier4_other_zip
        weak_match = True

    primary_ids = {(a["id"], a["name"]) for a in primary}
    fallbacks = [a for a in uploaded if (a["id"], a["name"]) not in primary_ids]
    return primary, fallbacks, weak_match


def build_vi_asset_fingerprint(source_kind: str, items: list[dict[str, Any]]) -> str:
    """构造上游资源指纹；单个 Release 附件保持纯数字 ID，与现有 state/upstream.json 完全兼容。"""
    if source_kind == "release_assets":
        if len(items) == 1 and items[0].get("id"):
            return str(items[0]["id"])
        ordered = sorted(items, key=lambda item: (str(item.get("id") or ""), str(item.get("name") or "")))
        return ",".join(str(item.get("id") or item.get("name") or "") for item in ordered)
    if source_kind == "repo_files":
        ordered = sorted(items, key=lambda item: str(item.get("path") or ""))
        return "repo:" + ",".join(f"{item['path']}@{item.get('sha', '')[:12]}" for item in ordered)
    return ""


def fetch_vi_release(tag: str) -> dict[str, Any]:
    if tag == "latest":
        try:
            return github_api_get(f"repos/{VI_PATCH_REPO}/releases/latest")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            # 若上游全部为 prerelease 导致 /releases/latest 返回 404，则退回取最新非草稿 Release
            releases = github_api_get(f"repos/{VI_PATCH_REPO}/releases?per_page=10")
            for rel in releases:
                if not rel.get("draft"):
                    return rel
            raise ValueError(f"上游仓库 {VI_PATCH_REPO} 没有可用的 Release") from exc
    quoted_tag = urllib.parse.quote(tag, safe="")
    return github_api_get(f"repos/{VI_PATCH_REPO}/releases/tags/{quoted_tag}")


def is_recently_published(release: dict[str, Any], window_seconds: int = 900) -> bool:
    pub = release.get("published_at") or release.get("created_at") or ""
    if not pub:
        return False
    try:
        dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    return -60 <= age <= window_seconds


def find_vi_repo_xml_sources(ref: str, *, log_stream: TextIO = sys.stdout) -> list[dict[str, Any]]:
    """当 Release 未附带 XML 附件时，扫描上游仓库文件树中匹配 PPSA38500 的 XML 文件。"""
    try:
        commit_info = github_api_get(f"repos/{VI_PATCH_REPO}/commits/{urllib.parse.quote(ref, safe='')}")
        commit_sha = commit_info["sha"]
        tree_sha = commit_info["commit"]["tree"]["sha"]
        tree = github_api_get(f"repos/{VI_PATCH_REPO}/git/trees/{tree_sha}?recursive=1")
    except (urllib.error.HTTPError, KeyError, ValueError) as exc:
        log(f"[WARN] 扫描仓库 {VI_PATCH_REPO}@{ref} 文件树失败: {exc}", stream=log_stream)
        return []

    tid_lower = VI_TITLE_ID.casefold()
    found: list[dict[str, Any]] = []
    for item in tree.get("tree") or []:
        if item.get("type") != "blob":
            continue
        rel_path = str(item.get("path") or "")
        posix_path = normalize_archive_path(rel_path)
        if posix_path.suffix.casefold() != ".xml":
            continue
        if tid_lower not in posix_path.name.casefold():
            continue
        encoded_path = urllib.parse.quote(rel_path, safe="/")
        found.append(
            {
                "id": str(item.get("sha") or ""),
                "sha": str(item.get("sha") or ""),
                "path": rel_path,
                "name": rel_path,
                "url": f"https://raw.githubusercontent.com/{VI_PATCH_REPO}/{commit_sha}/{encoded_path}",
                "kind": "xml",
            }
        )
    found.sort(key=lambda x: x["path"].casefold())
    return found


def find_recent_release_with_xml(exclude_tag: str, *, log_stream: TextIO = sys.stdout) -> dict[str, Any] | None:
    """向前查找最近一个包含 XML/ZIP 附件的非草稿正式 Release。"""
    try:
        releases = github_api_get(f"repos/{VI_PATCH_REPO}/releases?per_page=10")
    except (urllib.error.HTTPError, ValueError) as exc:
        log(f"[WARN] 拉取历史 Release 列表失败: {exc}", stream=log_stream)
        return None

    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        if rel.get("tag_name") == exclude_tag:
            continue
        primary, fallbacks, weak_match = select_vi_release_assets(rel)
        if not primary:
            continue
        candidate = {
            "vi_tag": str(rel["tag_name"]),
            "vi_asset_id": build_vi_asset_fingerprint("release_assets", primary),
            "kind": "release_assets",
            "assets": primary,
            "fallback_assets": fallbacks,
            "description": f"回退历史 Release {rel['tag_name']} ({', '.join(a['name'] for a in primary)})",
        }
        if weak_match:
            try:
                load_vi_patches_from_source(candidate, log_stream=log_stream)
            except Exception:
                continue
        return candidate
    return None


def load_vi_patches_from_source(source: dict[str, Any], *, log_stream: TextIO = sys.stdout) -> dict[str, bytes]:
    """根据已解析的来源清单下载并解析所有有效的 PPSA38500 XML。"""
    primary_assets = list(source.get("assets") or [])
    fallback_assets = list(source.get("fallback_assets") or [])
    groups = [primary_assets]
    if fallback_assets:
        groups.append(fallback_assets)

    scanned_entries: list[str] = []
    errors: list[str] = []

    for group_idx, assets in enumerate(groups):
        if not assets:
            continue
        if group_idx > 0:
            log("[WARN] 主选附件未解析到有效 XML，继续尝试同 Release 其他备选附件", stream=log_stream)

        version_buckets: dict[str, list[ET.Element]] = {}
        version_seen: dict[str, set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]]] = {}
        mask_bucket: list[ET.Element] = []
        mask_seen: set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]] = set()
        title_ids_by_version: dict[str, list[str]] = {}
        global_title_ids: list[str] = []

        for asset in assets:
            url = str(asset.get("url") or "")
            name = str(asset.get("name") or url)
            kind = str(asset.get("kind") or ("zip" if name.casefold().endswith(".zip") else "xml"))
            log(f"[INFO] 拉取 VI-Patch 资源: {name} ({url})", stream=log_stream)
            raw = http_get(url)
            if kind == "zip":
                extract_vi_patches_from_zip(
                    raw,
                    name,
                    version_buckets,
                    version_seen,
                    mask_bucket,
                    mask_seen,
                    title_ids_by_version,
                    global_title_ids,
                    scanned_entries,
                    errors,
                    log_stream=log_stream,
                )
            else:
                norm_path = normalize_archive_path(str(asset.get("path") or name))
                scanned_entries.append(name)
                extract_vi_patches_from_xml(
                    raw,
                    name,
                    norm_path,
                    version_buckets,
                    version_seen,
                    mask_bucket,
                    mask_seen,
                    title_ids_by_version,
                    global_title_ids,
                    errors,
                    log_stream=log_stream,
                )

        patches = finalize_vi_patch_map(
            version_buckets, version_seen, mask_bucket, title_ids_by_version, global_title_ids
        )
        if patches:
            return patches

    detail_parts = []
    if scanned_entries:
        detail_parts.append(f"已扫描条目: {', '.join(scanned_entries[:20])}")
    if errors:
        detail_parts.append(f"解析详情: {'; '.join(errors[:10])}")
    detail = f"（{'；'.join(detail_parts)}）" if detail_parts else ""
    raise ValueError(f"VI-Patch 来源中未找到有效的 {VI_XML_FILENAME}{detail}")


def resolve_vi_source(
    tag: str = "latest",
    *,
    retry_missing: bool = False,
    retry_attempts: int = 3,
    retry_delay: int = 20,
    log_stream: TextIO = sys.stdout,
) -> dict[str, Any]:
    """
    自动解析 VI-Patch 上游 XML 来源，支持以下变动场景：
      1. Release 附件改名（任意 .zip / .xml）；
      2. 单文件或多文件裸 .xml 附件；
      3. 新 Release 刚发布尚未传完附件时的短时重试；
      4. Release 无 XML 附件时（如 payload-only 更新或迁移至仓库目录），在历史完整 Release 与仓库源码 XML 间智能回退。
    """
    release = fetch_vi_release(tag)
    actual_tag = str(release.get("tag_name") or tag)
    primary, fallbacks, weak_match = select_vi_release_assets(release)

    if (not primary or weak_match) and retry_missing and tag == "latest" and is_recently_published(release):
        for attempt in range(1, retry_attempts + 1):
            log(
                f"[INFO] VI-Patch Release {actual_tag} 刚发布且暂未检测到明确 XML 附件，{retry_delay}s 后第 {attempt}/{retry_attempts} 次重试",
                stream=log_stream,
            )
            time.sleep(retry_delay)
            release = fetch_vi_release(tag)
            actual_tag = str(release.get("tag_name") or tag)
            primary, fallbacks, weak_match = select_vi_release_assets(release)
            if primary and not weak_match:
                break

    if primary:
        candidate = {
            "vi_tag": actual_tag,
            "vi_asset_id": build_vi_asset_fingerprint("release_assets", primary),
            "kind": "release_assets",
            "assets": primary,
            "fallback_assets": fallbacks,
            "description": f"Release {actual_tag} ({', '.join(a['name'] for a in primary)})",
        }
        if not weak_match:
            return candidate
        # 仅命中陌生 .zip 附件时，先验证其中确实包含有效 PPSA38500 XML，避免误把非补丁压缩包当成 XML 源
        try:
            load_vi_patches_from_source(candidate, log_stream=log_stream)
            return candidate
        except Exception as exc:
            log(f"[WARN] Release {actual_tag} 备选压缩包不含有效 {VI_XML_FILENAME} ({exc})，继续回退探测", stream=log_stream)

    # Release 中没有任何 .zip / .xml 附件：尝试仓库源码 XML 与历史最近含 XML 的 Release
    log(f"[WARN] VI-Patch Release {actual_tag} 未包含 XML/ZIP 附件，尝试兼容回退探测", stream=log_stream)
    repo_ref = "main" if tag == "latest" else actual_tag
    repo_files = find_vi_repo_xml_sources(repo_ref, log_stream=log_stream)
    repo_source: dict[str, Any] | None = None
    if repo_files:
        repo_source = {
            "vi_tag": actual_tag,
            "vi_asset_id": build_vi_asset_fingerprint("repo_files", repo_files),
            "kind": "repo_files",
            "assets": repo_files,
            "fallback_assets": [],
            "description": f"仓库 {VI_PATCH_REPO}@{repo_ref} ({', '.join(f['path'] for f in repo_files)})",
        }

    recent_release_source = (
        find_recent_release_with_xml(actual_tag, log_stream=log_stream) if tag == "latest" else None
    )

    if repo_source and recent_release_source:
        # 对比仓库 XML 与最近历史 Release 的版本覆盖度，防止 payload-only Release 误将多版本降级成单版本
        try:
            repo_patches = load_vi_patches_from_source(repo_source, log_stream=log_stream)
            recent_patches = load_vi_patches_from_source(recent_release_source, log_stream=log_stream)
            if set(recent_patches).issubset(set(repo_patches)):
                log(
                    f"[INFO] 仓库 XML 已完整覆盖版本 {sorted(repo_patches)}，切换使用仓库源码 XML",
                    stream=log_stream,
                )
                return repo_source
            log(
                f"[WARN] 仓库源码 XML 仅包含版本 {sorted(repo_patches)}，少于历史 Release {recent_release_source['vi_tag']} "
                f"的版本 {sorted(recent_patches)}，沿用历史 Release 避免丢失版本",
                stream=log_stream,
            )
            return recent_release_source
        except Exception as exc:
            log(f"[WARN] 比较回退来源失败 ({exc})，优先沿用历史 Release {recent_release_source['vi_tag']}", stream=log_stream)
            return recent_release_source

    if recent_release_source:
        log(f"[WARN] 沿用最近包含 XML 的历史 Release {recent_release_source['vi_tag']}", stream=log_stream)
        return recent_release_source

    if repo_source:
        log(f"[INFO] 使用仓库源码中的 XML: {repo_source['description']}", stream=log_stream)
        return repo_source

    asset_names = [str(a.get("name") or "") for a in (release.get("assets") or [])]
    raise ValueError(
        f"VI-Patch Release {actual_tag} 缺少可用 XML/ZIP 附件（现有附件: {asset_names}），且仓库回退探测未找到 {VI_XML_FILENAME}"
    )


def load_vi_patches() -> dict[str, bytes]:
    """读取并解析 VI-Patch 每个游戏版本对应的 XML，自动兼容上游附件与目录结构变动。"""
    source: dict[str, Any] | None = None
    if VI_PATCH_SOURCE_JSON:
        try:
            parsed = json.loads(VI_PATCH_SOURCE_JSON)
            if isinstance(parsed, dict) and parsed.get("assets"):
                source = parsed
        except ValueError as exc:
            log(f"[WARN] VI_PATCH_SOURCE_JSON 解析失败 ({exc})，改为实时探测上游来源")

    if source is not None:
        try:
            patches = load_vi_patches_from_source(source)
            return patches
        except (urllib.error.HTTPError, ValueError) as exc:
            log(f"[WARN] 使用预解析来源加载失败 ({exc})，重新实时探测 VI-Patch 上游来源")

    resolved = resolve_vi_source(VI_PATCH_TAG)
    log(f"[INFO] 已解析 VI-Patch 来源: {resolved.get('description', resolved.get('vi_tag'))}")
    return load_vi_patches_from_source(resolved)


def combine_vi_documents(documents: list[bytes]) -> bytes:
    """将多个版本的 VI-Patch XML 合并为单个标准 XML（去重保留全部 TitleID 与 Metadata）。"""
    title_ids: list[str] = []
    metadatas: list[ET.Element] = []
    seen: set[tuple[str, str, str, tuple[tuple[tuple[str, str], ...], ...]]] = set()

    for content in documents:
        root = ET.fromstring(content)
        doc_tids = [(node.text or "").strip() for node in root.findall("TitleID/ID")]
        _add_unique_title_ids(title_ids, doc_tids)
        for meta in root.findall("Metadata"):
            _add_unique_metadata(metadatas, seen, meta)

    if not title_ids:
        title_ids = [VI_TITLE_ID]
    return serialize_patch_document(title_ids, metadatas)


def load_neo_xml() -> dict[str, bytes]:
    """从固定提交只读提取中文 XML。地区 ID 来自 TitleID，不按相似游戏名跨区复制。"""
    revision = NEO_COMMIT or github_api_get(f"repos/{NEO_REPO}/commits/main")["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("NeoEnabler 提交号无效")
    raw = http_get(f"https://codeload.github.com/{NEO_REPO}/zip/{revision}")
    result: dict[str, bytes] = {}
    blobs: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for info in zf.infolist():
            path = PurePosixPath(info.filename)
            if len(path.parts) != 3 or path.parent.name != "xml-zh" or path.suffix != ".xml":
                continue
            if info.file_size > MAX_ZIP_ENTRY_BYTES:
                raise ValueError(f"XML 过大 {path}")
            content = zf.read(info)
            if path.name in blobs:
                raise ValueError(f"NeoEnabler XML 文件名重复 {path}")
            blobs[path.name] = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
            root = ET.fromstring(content)
            ids = [node.text or "" for node in root.findall("TitleID/ID")]
            if not ids or not root.findall("Metadata"):
                raise ValueError(f"缺少游戏 ID 或补丁 {path}")
            for tid in ids:
                if not re.fullmatch(r"CUS[AB][0-9]{5}", tid) or tid in result:
                    raise ValueError(f"游戏 ID 错误或重复 {tid}，文件 {path}")
                result[tid] = content
        # The same manifest powers the offline fallback in the Chinese application.
        index, = [n for n in zf.namelist() if n.split("/")[1:] == ["assets", "xml-zh-index.json"]]
        manifest = json.loads(zf.read(index))
        prefix = f"https://raw.githubusercontent.com/{NEO_REPO}/main/xml-zh/"
        if (len(blobs) != len(manifest) or
                {prefix + n: h for n, h in blobs.items()} != {e["download_url"]: e["sha"] for e in manifest}):
            raise ValueError("中文目录与索引不一致")
    tree = b"".join(b"100644 " + n.encode() + b"\0" + bytes.fromhex(blobs[n]) for n in sorted(blobs))
    if NEO_TREE and hashlib.sha1(b"tree %d\0" % len(tree) + tree).hexdigest() != NEO_TREE:
        raise ValueError("NeoEnabler 中文目录与巡检版本不一致")
    for tid, version in PROTECTED.items():
        if tid not in result or not any(
            version in m.get("AppVer", "").split(",") and "pro" in m.get("NeoRequires", "")
            for m in ET.fromstring(result[tid]).findall("Metadata")
        ):
            raise ValueError(f"NeoEnabler 缺少本地适配 {tid} {version}")
    return result


def merge_neo_xml(tid: str, existing: bytes | None, addition: bytes) -> bytes:
    """合并中文条目，已有同版本同内容优先保留原译名及开关标识。"""
    src = ET.fromstring(addition)
    if tid not in [n.text for n in src.findall("TitleID/ID")]:
        raise ValueError(f"NeoEnabler XML 不适用于 {tid}")
    target = ET.fromstring(existing) if existing else None
    items = target.findall("Metadata") if target is not None else []
    for meta in src.findall("Metadata"):
        name, version, elf, lines = metadata_dedup_key(meta)
        for old in items:
            old_name, old_ver, old_elf, old_lines = metadata_dedup_key(old)
            if (version, elf) != (old_ver, old_elf):
                continue
            if old_lines != lines:
                if old_name == name and old.get("Title") == meta.get("Title"):
                    raise ValueError(f"同名补丁指令冲突 {tid} {version} {name}")
                continue
            if tid in PROTECTED and PROTECTED[tid] in version.split(",") and meta.get("NeoRequires"):
                # Preserve the tested names and therefore the user's settings hashes.
                items[items.index(old)] = meta
                break
            # 部分游戏的 60 和 120 帧共用指令，120 Hz 输出仍需独立开关。
            needs = meta.get("NeoRequires", "")
            if "120hz" in needs and "120" not in old_name and "120hz" not in old.get("NeoRequires", ""):
                continue
            if needs:
                old.set("NeoRequires", needs)
            break
        else:
            items.append(meta)
    return serialize_patch_document([tid], items)


def build_all() -> None:
    verify_translation = os.environ.get("VERIFY_TRANSLATION_API") == "true"
    if verify_translation:
        sample = "Enable subtitles in the game settings."
        translation = translate_batch("Note", [sample], {}).get(sample, "")
        if not any("\u4e00" <= char <= "\u9fff" for char in translation):
            raise SystemExit("::error::模型 API 验证失败，样例未返回有效中文")
        log("[OK] 模型 API 验证通过（1 条独立样例）")

    files: dict[str, bytes] = {}

    # 1. 先加载历史基线 1792785960，保证历史所有 XML 全量保留
    base_url = f"https://github.com/illusionyy/PS-Game-Patch/releases/download/{BASE_GAME_PATCH_TAG}/patch1.zip"
    load_zip_into_map(base_url, files)

    # 2. 若上游 PS-Game-Patch 有新 Release，再叠加覆盖最新文件
    if LATEST_GAME_PATCH_TAG and LATEST_GAME_PATCH_TAG != BASE_GAME_PATCH_TAG:
        latest_url = f"https://github.com/illusionyy/PS-Game-Patch/releases/download/{LATEST_GAME_PATCH_TAG}/patch1.zip"
        load_zip_into_map(latest_url, files)

    # 3. 保留独立包的全部版本。历史底包中的同名 GTA VI XML 由新版替换。
    vi_patches = load_vi_patches()
    vi_versions = sorted(vi_patches, key=version_sort_key)
    latest_vi_version = vi_versions[-1]
    vi_files = {f"{version}/{VI_XML_FILENAME}": vi_patches[version] for version in vi_versions}
    files = {
        path: content
        for path, content in files.items()
        if PurePosixPath(path).name.casefold() != VI_XML_FILENAME.casefold()
    }

    # 4. 读取持久化词典，扫描全部唯一待翻译文本
    glossary = load_json(TRANS_DIR / "glossary.json")
    titles_map = load_json(TRANS_DIR / "titles.json")
    names_map = load_json(TRANS_DIR / "names.json")
    notes_map = load_json(TRANS_DIR / "notes.json")

    missing_titles: set[str] = set()
    missing_names: set[str] = set()
    missing_notes: set[str] = set()
    parsed_xmls: dict[str, tuple[ET.Element, list[list[dict[str, str]]]]] = {}

    for path, content in {**files, **vi_files}.items():
        if not path.casefold().endswith(".xml"):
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
        if path in vi_files:
            vi_files[path] = serialized
        else:
            files[path] = serialized

    # 中文 NeoEnabler XML 已在源仓库完成翻译，不经模型重译。
    neo = load_neo_xml()
    for tid, addition in neo.items():
        path = f"patches/xml_orbis/{tid}.xml"
        files[path] = merge_neo_xml(tid, files.get(path), addition)
    latest_vi_xml = vi_files[f"{latest_vi_version}/{VI_XML_FILENAME}"]
    vi_install_path = f"patches/xml_prospero/{VI_XML_FILENAME}"
    files[vi_install_path] = latest_vi_xml
    dir_counts = Counter(
        PurePosixPath(path).parent.as_posix() for path in files if path.casefold().endswith(".xml")
    )

    # 7. 更新版本元数据文件
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    ver_msg = (
        f"PS Patch System 中文整合补丁包\n"
        f"构建时间: {now_str}\n"
        f"PS-Game-Patch 基线/最新: {BASE_GAME_PATCH_TAG} / {LATEST_GAME_PATCH_TAG}\n"
        f"VI-Patch Release: {VI_PATCH_TAG}\n"
        f"GTA VI 全量包版本: {latest_vi_version}\n"
    ).encode("utf-8")
    if NEO_COMMIT:
        ver_msg += f"NeoEnabler-zh {NEO_COMMIT} / xml-zh {NEO_TREE}\n".encode()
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
    for tid in STANDALONE_IDS:
        (DIST_DIR / f"{tid}.xml").write_bytes(files[f"patches/xml_orbis/{tid}.xml"])
    out_zip = DIST_DIR / "patch1-zh.zip"
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for path in sorted(files):
            zout.writestr(path, files[path])

    vi_xml_dir = DIST_DIR / "vi-patch-xml"
    vi_xml_dir.mkdir(parents=True, exist_ok=True)
    for old_f in vi_xml_dir.glob("*.xml"):
        old_f.unlink()

    # 同一 Title ID 的所有版本合在独立包的标准安装路径中，原版按 AppVer 读取。
    combined_vi_xml = combine_vi_documents(list(vi_files.values()))
    ET.fromstring(combined_vi_xml)

    vi_zip = DIST_DIR / "vi-patch-zh.zip"
    with zipfile.ZipFile(vi_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as vz:
        vz.writestr(vi_install_path, combined_vi_xml)
        for path, content in vi_files.items():
            vz.writestr(path, content)
            version = PurePosixPath(path).parent.name
            (vi_xml_dir / f"{VI_TITLE_ID}-{version}.xml").write_bytes(content)
        vz.writestr("vi-patch-build.txt", ver_msg)
    (vi_xml_dir / VI_XML_FILENAME).write_bytes(latest_vi_xml)

    summary = (
        f"- 构建时间：`{now_str}`\n"
        f"- 已合入 NeoEnabler 中文 XML，覆盖 {len(neo)} 个游戏 ID，含港版《尼尔》1.04 三档和亚洲版《神秘海域：德雷克合集》1.02 三部各五档。\n"
        f"- 全量包 XML 总数：**{sum(dir_counts.values())}**（`xml_orbis`: {dir_counts.get('patches/xml_orbis', 0)}，"
        f"`xml_prospero`: {dir_counts.get('patches/xml_prospero', 0)}，`xml`: {dir_counts.get('patches/xml', 0)}）\n"
        f"- VI-Patch 独立包包含版本：`{', '.join(vi_versions)}`，可安装 `{vi_install_path}` 同时载入这些版本\n"
        f"- 全量包及 `{VI_XML_FILENAME}` 采用 GTA VI 版本：`{latest_vi_version}`\n"
        f"- 本次自动翻译成功：Title={len(new_t)}，Name={len(new_n)}，Note={len(new_nt)}\n"
        f"- 保留原文的待翻译词条：Title={len(missing_titles) - len(new_t)}，"
        f"Name={len(missing_names) - len(new_n)}，Note={len(missing_notes) - len(new_nt)}\n"
    )
    if verify_translation:
        summary += "- 模型 API 验证：通过（1 条独立样例）\n"
    (DIST_DIR / "xml_summary.txt").write_text(summary, encoding="utf-8")
    log(
        f"[OK] 成功生成 {out_zip} ({out_zip.stat().st_size:,} bytes) 与 "
        f"{vi_zip} ({vi_zip.stat().st_size:,} bytes)\n{summary}"
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="PS Patch System 中文补丁自动拉取与打包工具")
    parser.add_argument(
        "--resolve-vi-upstream",
        action="store_true",
        help="仅探测 VI-Patch 上游最新 XML 来源并以 JSON 输出到标准输出",
    )
    parser.add_argument(
        "--vi-tag",
        default=VI_PATCH_TAG,
        help="指定要探测的 VI-Patch Release 标签（默认 latest）",
    )
    parser.add_argument(
        "--retry-missing",
        action="store_true",
        help="当最新 Release 刚发布且暂缺 XML 附件时短暂等待重试",
    )
    args = parser.parse_args(argv)

    if args.resolve_vi_upstream:
        try:
            resolved = resolve_vi_source(
                args.vi_tag,
                retry_missing=args.retry_missing,
                log_stream=sys.stderr,
            )
        except Exception as exc:
            log(f"::error::{exc}", stream=sys.stderr)
            raise SystemExit(1) from exc
        print(json.dumps(resolved, ensure_ascii=False))
        return

    build_all()


if __name__ == "__main__":
    main()
