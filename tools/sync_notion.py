#!/usr/bin/env python3
"""把 Notion「Blog, Manuscript, & Protocols」里可发布的稿子同步到本站。

用法::

    python3 tools/sync_notion.py                 # 同步全部可发布的 Blogs / Protocols / Manuscripts
    python3 tools/sync_notion.py --section blog  # 只同步 Blogs
    python3 tools/sync_notion.py --dry-run       # 只打印将要做的改动
    python3 tools/sync_notion.py --fonts         # 同步后重建手写字体子集

规则：

* 只读 Notion，不修改数据库里的任何状态。Notion 是这些稿子的唯一来源。
* 每篇生成 ``<栏目>/<日期>-<标题>/index.typ``，文件顶部带
  ``// notion-id: <page-id>``。再次运行时按这个标记找到旧目录：内容变了就
  覆盖，日期或标题变了就把旧目录改名，不再可发布的稿子只报告、不删除。
* 按类型分流：``Blogs`` 进 ``content/Blog``，``Protocols`` / ``Manuscripts``
  进 ``content/Writings``。``Reports`` 不同步。
* 同步后更新对应栏目索引（``content/_data/posts.typ`` /
  ``content/_data/writings.typ``），即列表页和文末翻页的数据源。
* Notion 没有「描述」属性时，沿用已有文件里手写的 description；新稿则取正文
  第一段开头。

认证按以下顺序解析：``--token`` > ``NOTION_API_TOKEN`` 环境变量 > ``ntn``
命令行（已登录时直接复用它的凭据）。
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTENT_DIR = ROOT / "content"

# 「Blog, Manuscript, & Protocols」数据库的 data source。数据库重建后 ID 会变，
# 用 --data-source 覆盖，或设置 NOTION_BLOG_DATA_SOURCE。
DEFAULT_DATA_SOURCE = "f5b5b97d-cde8-828d-81ef-87a9cc71c342"

TYPE_PROP = "类型"
STATUS_PROP = "状态"
TITLE_PROP = "标题"
DATE_PROP = "日期"
DESC_PROP = "描述"
PUBLISH_STATUSES = ("可发布", "重新发布")


@dataclass(frozen=True)
class Section:
    """一个站点栏目：写入哪个目录，维护哪个索引文件，用哪个变量名。"""

    key: str
    content: str  # content/ 下的目录名
    index: str  # content/ 下的索引文件（相对路径）
    variable: str  # index 文件里 #let <variable> = ( ... ) 的变量名


# 栏目与 Notion 类型的映射。Blogs 是随笔，Protocols/Manuscripts 是实验流程与
# 文稿，共用 Writings 栏目；Reports 同步到本站没有意义。
SECTIONS = {
    "blog": Section("blog", "Blog", "_data/posts.typ", "posts"),
    "writings": Section("writings", "Writings", "_data/writings.typ", "writings"),
}

TYPE_SECTIONS = {
    "Blogs": "blog",
    "Protocols": "writings",
    "Manuscripts": "writings",
}

PUBLISHABLE_TYPES = tuple(TYPE_SECTIONS)


def section_for(kind: str) -> str | None:
    """Notion 类型 -> 栏目键；不同步的类型返回 None。"""
    return TYPE_SECTIONS.get(kind)

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"

NOTION_ID_RE = re.compile(r"^// notion-id: (\S+)\s*$", re.MULTILINE)
DESCRIPTION_RE = re.compile(r'description:\s*"((?:[^"\\]|\\.)*)"')

# 文件名里不安全的字符，以及中文标点里习惯用连字符代替的几个。
SLUG_UNSAFE_RE = re.compile(r'[\\/:*?"<>|：、，,\s]+')
SLUG_TRIM = "。．.！!？?-"

MARKUP_SPECIAL = "\\#*_`$<>[]~@"


class NotionError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Notion 访问：有 token 就直接发 HTTP，否则复用 ntn 的登录态
# ---------------------------------------------------------------------------


class Notion:
    def __init__(self, token: str | None = None) -> None:
        self.token = token or os.environ.get("NOTION_API_TOKEN") or None

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        if self.token:
            return self._http(method, path, body)
        return self._ntn(method, path, body)

    def _http(self, method: str, path: str, body: dict | None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{NOTION_API_BASE}/{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Notion-Version": NOTION_VERSION,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise NotionError(f"{method} /{path} -> HTTP {exc.code}: {detail}") from exc

    def _ntn(self, method: str, path: str, body: dict | None) -> dict:
        # 内部路径不带 /v1（拼在 API_BASE 后面），ntn 需要完整的 v1/... 路径。
        cmd = ["ntn", "api", path if path.startswith("v1/") else f"v1/{path}"]
        tmp_name = None
        try:
            if body is not None:
                with tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False, encoding="utf-8"
                ) as tmp:
                    json.dump(body, tmp)
                    tmp_name = tmp.name
                cmd += ["-d", f"@{tmp_name}"]
            if method != "GET":
                cmd += ["-X", method]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        finally:
            if tmp_name:
                pathlib.Path(tmp_name).unlink(missing_ok=True)

        if proc.returncode != 0:
            raise NotionError(
                f"ntn api {path} 失败：{proc.stderr.strip() or proc.stdout.strip()}"
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise NotionError(f"ntn 返回的不是 JSON：{proc.stdout[:300]}") from exc


def paginate(fetch, **kwargs):
    """按 has_more / next_cursor 收集分页结果。"""
    cursor = None
    while True:
        payload = fetch(cursor, **kwargs)
        yield from payload.get("results", [])
        if not payload.get("has_more"):
            return
        cursor = payload.get("next_cursor")


def fetch_data_source(client: Notion, ds_id: str) -> dict:
    return client.request("GET", f"data_sources/{ds_id}")


def query_entries(client: Notion, ds_id: str) -> list[dict]:
    filt = {
        "and": [
            {
                "or": [
                    {"property": TYPE_PROP, "select": {"equals": kind}}
                    for kind in PUBLISHABLE_TYPES
                ]
            },
            {
                "or": [
                    {"property": STATUS_PROP, "status": {"equals": status}}
                    for status in PUBLISH_STATUSES
                ]
            },
        ]
    }

    def page(cursor, **_: object) -> dict:
        body: dict = {"filter": filt, "page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        return client.request("POST", f"data_sources/{ds_id}/query", body)

    return list(paginate(page))


def fetch_children(client: Notion, page_id: str, depth: int = 0) -> list[dict]:
    """取一个页面的块，需要时递归取子块。"""
    if depth > 8:
        return []

    def page(cursor, **_: object) -> dict:
        params = {"page_size": "100"}
        if cursor:
            params["start_cursor"] = cursor
        query = urllib.parse.urlencode(params)
        return client.request("GET", f"blocks/{page_id}/children?{query}")

    blocks = list(paginate(page))
    for block in blocks:
        kind = block.get("type")
        if block.get("has_children") and kind not in {"child_page", "child_database"}:
            block["_children"] = fetch_children(client, block["id"], depth + 1)
    return blocks


# ---------------------------------------------------------------------------
# Notion 属性读取
# ---------------------------------------------------------------------------


def plain_text(rich: list[dict] | None) -> str:
    return "".join(seg.get("plain_text", "") for seg in (rich or []))


def prop_title(props: dict, name: str) -> str:
    prop = props.get(name, {})
    return plain_text(prop.get("title"))


def prop_date(props: dict, name: str) -> str | None:
    prop = props.get(name, {})
    value = prop.get("date") or {}
    return value.get("start")


def prop_text(props: dict, name: str) -> str:
    prop = props.get(name, {})
    kind = prop.get("type")
    if kind in {"rich_text", "title"}:
        return plain_text(prop.get(kind))
    if kind == "select":
        return (prop.get("select") or {}).get("name", "")
    return ""


# ---------------------------------------------------------------------------
# 目录名与 Typst 序列化
# ---------------------------------------------------------------------------


def slugify(title: str) -> str:
    slug = SLUG_UNSAFE_RE.sub("-", title.strip())
    slug = re.sub(r"-{2,}", "-", slug).strip(SLUG_TRIM)
    return slug[:80] or "untitled"


def protocol_slug(title: str) -> str:
    """流程/文稿标题常带「01-」这类序号；目录名去掉开头序号，只留标题。"""
    slug = slugify(title)
    return re.sub(r"^[0-9]{1,3}[.\-)]*", "", slug).strip(SLUG_TRIM) or "untitled"


def typst_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def escape_markup(text: str) -> str:
    text = text.replace("\\", "\\\\")
    return "".join("\\" + ch if ch in MARKUP_SPECIAL else ch for ch in text)


def raw_inline(text: str) -> str:
    fence = "`" * (max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence}{text}{fence}"


def rich_text(segments: list[dict]) -> str:
    parts: list[str] = []
    for seg in segments or []:
        text = seg.get("plain_text", "")
        if not text:
            continue
        if seg.get("type") == "equation":
            parts.append("$" + seg["equation"]["expression"] + "$")
            continue

        annotations = seg.get("annotations", {})
        if annotations.get("code"):
            piece = raw_inline(text)
        else:
            piece = escape_markup(text)
            if annotations.get("bold"):
                piece = f"*{piece}*"
            if annotations.get("italic"):
                piece = f"_{piece}_"
            if annotations.get("strikethrough"):
                piece = f"#strike[{piece}]"
            if annotations.get("underline"):
                piece = f"#underline[{piece}]"

        href = seg.get("href")
        if href:
            piece = f"#link({typst_string(href)})[{piece}]"
        parts.append(piece)
    return "".join(parts)


def fix_line_starts(text: str) -> str:
    """段首的 = - + / 会被 Typst 当成标题或列表，转义掉。"""
    lines = []
    for line in text.split("\n"):
        if line[:1] in {"=", "-", "+", "/"}:
            line = "\\" + line
        lines.append(line)
    return "\n".join(lines)


def indent_block(text: str, level: int) -> str:
    pad = "  " * level
    return "\n".join(pad + line if line else line for line in text.split("\n"))


# ---------------------------------------------------------------------------
# 块 -> Typst
# ---------------------------------------------------------------------------


class BlockRenderer:
    def __init__(self, client: Notion, image_dir: pathlib.Path | None) -> None:
        self.client = client
        self.image_dir = image_dir
        self.image_count = 0

    def render(self, blocks: list[dict], level: int = 0) -> str:
        chunks: list[str] = []
        for block in blocks:
            out = self.render_one(block, level)
            if out:
                chunks.append(out)
        return "\n\n".join(chunks)

    def children(self, block: dict, level: int) -> str:
        kids = block.get("_children") or []
        return self.render(kids, level + 1) if kids else ""

    def render_one(self, block: dict, level: int) -> str:
        kind = block.get("type", "")
        data = block.get(kind, {}) or {}
        text = rich_text(data.get("rich_text", []))

        if kind == "paragraph":
            body = fix_line_starts(text)
            nested = self.children(block, level)
            return "\n\n".join(part for part in (body, nested) if part)

        if kind in {"heading_1", "heading_2", "heading_3"}:
            marks = {"heading_1": "==", "heading_2": "===", "heading_3": "===="}
            return f"{marks[kind]} {text}" if text else ""

        if kind == "bulleted_list_item":
            line = f"- {text}"
            nested = self.children(block, level)
            return "\n".join(part for part in (indent_block(line, level), nested) if part)

        if kind == "numbered_list_item":
            line = f"+ {text}"
            nested = self.children(block, level)
            return "\n".join(part for part in (indent_block(line, level), nested) if part)

        if kind == "to_do":
            mark = "☑" if data.get("checked") else "☐"
            line = f"- {mark} {text}"
            nested = self.children(block, level)
            return "\n".join(part for part in (indent_block(line, level), nested) if part)

        if kind == "quote":
            body = f"#quote(block: true)[{text}]" if text else ""
            nested = self.children(block, level)
            return "\n\n".join(part for part in (body, nested) if part)

        if kind == "callout":
            icon = (data.get("icon") or {}).get("emoji", "")
            label = f"{icon} {text}".strip()
            body = f"#quote(block: true)[{label}]" if label else ""
            nested = self.children(block, level)
            return "\n\n".join(part for part in (body, nested) if part)

        if kind == "toggle":
            summary = f"*{text}*" if text else ""
            nested = self.children(block, level)
            return "\n\n".join(part for part in (summary, nested) if part)

        if kind == "code":
            code = plain_text(data.get("rich_text", []))
            lang = data.get("language", "")
            lang = "" if lang in {"plain text", "plaintext"} else lang
            fence = "`" * (max((len(m) for m in re.findall(r"`+", code)), default=0) + 2)
            body = f"{fence}{lang}\n{code}\n{fence}"
            nested = self.children(block, level)
            return "\n\n".join(part for part in (body, nested) if part)

        if kind == "divider":
            # Typst 的 HTML 导出没有 horizontalrule；直接发一个 <hr>。
            return '#html.elem("hr")'

        if kind == "image":
            return self.render_image(block, data)

        if kind in {"bookmark", "embed", "link_preview"}:
            url = data.get("url", "")
            title = plain_text(data.get("caption")) or url
            return f'#link({typst_string(url)})[{escape_markup(title)}]' if url else ""

        if kind == "synced_block":
            return self.children(block, level)

        if kind in {"child_page", "child_database"}:
            title = data.get("title", block.get("id", ""))
            return f"// [notion] 未同步的子页面：{title}"

        if kind == "table":
            return f"// [notion] 未同步的表格：{block.get('id', '')}"

        return f"// [notion] 未同步的块类型：{kind}"

    def render_image(self, block: dict, data: dict) -> str:
        source = data.get("type")
        caption = plain_text(data.get("caption")) or ""
        if source == "external":
            url = (data.get("external") or {}).get("url", "")
            if not url:
                return ""
            # Typst 不会远程取图，直接发一个 <img>。
            return (
                "#html.elem(\"img\", attrs: ("
                f"src: {typst_string(url)}, "
                f"alt: {typst_string(caption)}, "
                'style: "max-width:100%"'
                "))"
            )
        if source != "file" or self.image_dir is None:
            return f"// [notion] 未同步的图片：{block.get('id', '')}"

        url = (data.get("file") or {}).get("url", "")
        if not url:
            return ""
        self.image_count += 1
        suffix = pathlib.Path(urllib.parse.urlparse(url).path).suffix or ".png"
        name = f"notion-{self.image_count:02d}{suffix}"
        target = self.image_dir / "imgs" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=120) as resp:
            target.write_bytes(resp.read())

        rel = f"imgs/{name}"
        if caption:
            return (
                "#figure(\n"
                f"  image({typst_string(rel)}, width: 100%),\n"
                f"  caption: [{escape_markup(caption)}],\n"
                ")"
            )
        return f"#image({typst_string(rel)}, width: 100%)"


# ---------------------------------------------------------------------------
# 生成文章文件
# ---------------------------------------------------------------------------


def existing_posts_by_notion_id(section: Section) -> dict[str, pathlib.Path]:
    found: dict[str, pathlib.Path] = {}
    target_dir = CONTENT_DIR / section.content
    for index in target_dir.glob("*/index.typ"):
        match = NOTION_ID_RE.search(index.read_text(encoding="utf-8"))
        if match:
            found[match.group(1)] = index.parent
    return found


def existing_description(index: pathlib.Path) -> str:
    try:
        text = index.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = DESCRIPTION_RE.search(text)
    if not match:
        return ""
    raw = match.group(1)
    return raw.replace("\\\\", "\\").replace('\\"', '"')


def derive_description(blocks: list[dict], limit: int = 100) -> str:
    for block in blocks:
        if block.get("type") != "paragraph":
            continue
        text = plain_text((block.get("paragraph") or {}).get("rich_text")).strip()
        text = re.sub(r"\s+", " ", text)
        if text:
            return text if len(text) <= limit else text[: limit - 1] + "…"
    return ""


def compose_post(
    *,
    notion_id: str,
    title: str,
    description: str,
    body: str,
) -> str:
    parts = [
        f"// notion-id: {notion_id}",
        '// 由 tools/sync_notion.py 从 Notion 生成；修改请在 Notion 里改。',
        '#import "../../../config.typ": template, tufted',
        "#show: template.with(",
        f"  title: {typst_string(title)},",
        f"  description: {typst_string(description)},",
        ').with(lang: "zh")',
        "",
        f"== {escape_markup(title)}",
        "",
        body,
        "",
    ]
    return "\n".join(parts)


def sync_entry(
    client: Notion,
    entry: dict,
    section: Section,
    *,
    dry_run: bool,
) -> tuple[str, pathlib.Path, bool]:
    """同步一篇，返回 (标题, 目标目录, 是否写入)。"""
    props = entry.get("properties", {})
    notion_id = entry["id"]
    title = prop_title(props, TITLE_PROP)
    if not title:
        raise NotionError(f"条目 {notion_id} 没有标题")

    date = prop_date(props, DATE_PROP) or entry.get("created_time", "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        date = (entry.get("created_time") or "1970-01-01")[:10]

    # 随笔标题就是正文标题；流程/文稿去掉「01-」这类序号再进目录名。
    slug = slugify(title) if section.key == "blog" else protocol_slug(title)
    target = CONTENT_DIR / section.content / f"{date}-{slug}"
    previous = existing_posts_by_notion_id(section).get(notion_id)

    if dry_run:
        print(f"  → {title}\n    {target.relative_to(ROOT)}")
        return title, target, False

    target.mkdir(parents=True, exist_ok=True)
    blocks = fetch_children(client, notion_id)
    renderer = BlockRenderer(client, target)
    body = renderer.render(blocks)

    description = prop_text(props, DESC_PROP).strip()
    if not description and previous is not None:
        description = existing_description(previous / "index.typ")
    if not description:
        description = derive_description(blocks) or f"{title}"

    content = compose_post(
        notion_id=notion_id,
        title=title,
        description=description,
        body=body.strip(),
    )

    index = target / "index.typ"
    if index.exists() and index.read_text(encoding="utf-8") == content:
        return title, target, False
    index.write_text(content, encoding="utf-8")

    if previous is not None and previous != target and previous.exists():
        shutil.rmtree(previous)

    return title, target, True


# ---------------------------------------------------------------------------
# 栏目索引（content/_data/posts.typ、writings.typ）
# ---------------------------------------------------------------------------


ENTRY_RE = re.compile(
    r'\(\s*date:\s*"([^"]*)",\s*title:\s*"((?:[^"\\]|\\.)*)",\s*href:\s*"([^"]*)"\s*\)'
)


def merge_index_text(text: str, variable: str, entries: list[tuple[str, str, str]]) -> str:
    """把 (date, title, href) 合并进 ``#let <variable> = ( ... )``，按日期倒序。

    只改动这个数组，保留文件里的注释和其它内容；重复调用结果不变。
    """
    header_match = re.search(rf"#let {re.escape(variable)} = \(([\s\S]*?)^\)", text, re.MULTILINE)
    if not header_match:
        raise RuntimeError(f"索引里找不到 #let {variable} = ( ... ) 数组")

    existing = [
        {"date": m[0], "title": m[1], "href": m[2]}
        for m in ENTRY_RE.findall(header_match.group(1))
    ]

    by_href = {item["href"].rstrip("/"): item for item in existing}
    for date, title, href in entries:
        by_href[href.rstrip("/")] = {"date": date, "title": title, "href": href}

    ordered = sorted(by_href.values(), key=lambda item: item["date"], reverse=True)
    lines = "\n".join(
        f"  (date: {typst_string(item['date'])}, "
        f"title: {typst_string(item['title'])}, "
        f"href: {typst_string(item['href'])}),"
        for item in ordered
    )
    inner = f"\n{lines}\n" if lines else "\n"
    return text[: header_match.start(1)] + inner + text[header_match.end(1) :]


def update_index(section: Section, entries: list[tuple[str, str, str]], *, dry_run: bool) -> bool:
    path = CONTENT_DIR / section.index
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        text = path.read_text(encoding="utf-8")
    else:
        text = (
            f"// 站点栏目「{section.content}」的条目索引，由 tools/sync_notion.py 维护。\n"
            f"// 字段：date 为 YYYY-MM-DD（补零），href 可省略末尾斜杠。\n"
            f"#let {section.variable} = (\n)\n"
        )
    new_text = merge_index_text(text, section.variable, entries)
    if new_text == text and path.exists():
        return False
    if not dry_run:
        path.write_text(new_text, encoding="utf-8")
    return True


def rebuild_fonts() -> None:
    cmd = [
        "uv",
        "run",
        "--with",
        "fonttools",
        "--with",
        "brotli",
        "python3",
        str(ROOT / "tools" / "build_fonts.py"),
    ]
    subprocess.run(cmd, check=True, cwd=ROOT)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--data-source",
        default=os.environ.get("NOTION_BLOG_DATA_SOURCE", DEFAULT_DATA_SOURCE),
        help="Notion data source ID（默认：Blog, Manuscript, & Protocols）",
    )
    parser.add_argument("--token", help="Notion API token；默认读 NOTION_API_TOKEN 或复用 ntn 登录态")
    parser.add_argument(
        "--section",
        action="append",
        choices=tuple(SECTIONS),
        help="只同步指定栏目（可重复）；默认同步全部",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印将要同步的文章，不写文件")
    parser.add_argument("--fonts", action="store_true", help="同步后重建手写字体子集")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    client = Notion(args.token)
    active = {key: SECTIONS[key] for key in (args.section or list(SECTIONS))}

    schema = fetch_data_source(client, args.data_source)
    properties = schema.get("properties", {})
    for name in (TITLE_PROP, DATE_PROP, TYPE_PROP, STATUS_PROP):
        if name not in properties:
            raise NotionError(
                f"data source 缺少属性「{name}」；现有属性：{', '.join(properties)}"
            )

    entries = query_entries(client, args.data_source)
    print(
        f"Notion 里共 {len(entries)} 篇待同步"
        f"（{TYPE_PROP}∈{{{' / '.join(PUBLISHABLE_TYPES)}}}，"
        f"{STATUS_PROP}∈{{{' / '.join(PUBLISH_STATUSES)}}}）"
    )

    previous = {key: existing_posts_by_notion_id(section) for key, section in active.items()}
    synced: dict[str, list[tuple[str, str, str]]] = {key: [] for key in active}
    written = 0
    published_ids: set[str] = set()

    for entry in entries:
        kind = prop_text(entry.get("properties", {}), TYPE_PROP)
        key = section_for(kind)
        if key is None or key not in active:
            continue
        published_ids.add(entry["id"])
        section = active[key]
        title, target, changed = sync_entry(client, entry, section, dry_run=args.dry_run)
        date = target.name[:10]
        href = f"/{section.content}/{target.name}/"
        synced[key].append((date, title, href))
        if changed:
            written += 1

    index_changed = False
    for key, section in active.items():
        if update_index(section, synced[key], dry_run=args.dry_run):
            index_changed = True

    stale = [
        (section.content, notion_id, path)
        for key, section in active.items()
        for notion_id, path in previous[key].items()
        if notion_id not in published_ids
    ]
    if stale:
        print("\n以下稿件已不在可发布状态，脚本不会删除它们：")
        for content, notion_id, path in stale:
            print(f"  - {path.relative_to(ROOT)}  (notion-id: {notion_id})")

    total = sum(len(items) for items in synced.values())
    print(
        f"\n完成：{total} 篇待同步（"
        + "，".join(f"{SECTIONS[key].content} {len(items)}" for key, items in synced.items() if items)
        + f"），{written} 篇正文有更新，"
        f"栏目索引{'已更新' if index_changed else '无变化'}"
        + ("（dry-run，未写入）" if args.dry_run else "")
    )

    if args.fonts and not args.dry_run:
        print("\n重建手写字体子集…")
        rebuild_fonts()

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except NotionError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        raise SystemExit(1)
