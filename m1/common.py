"""Shared HTML parsing and Chinese retrieval tokenization for M1.

The parser deliberately mirrors the visible-text rules used by the project's
offline checker (``验收/check.py``) so a candidate's ``section`` can be located
again from the same HTML file.
"""
from __future__ import annotations

import hashlib
import html
import re
import struct
from html.parser import HTMLParser

BOUNDARY = re.compile(r"<hr\b[^>]*>", re.I)
NUMBERED = re.compile(r"^[一二三四五六七八九十百]+[、．.]")
MULTI_HEADING = re.compile(r"^[一二三四五六七八九十百]+[、．.]\s*关于")
CASE_NO = re.compile(r"争议案例分享\s*[（(]\s*(\d+)\s*[）)]")
REF_NO = re.compile(
    r"粤[\u4e00-\u9fff]{0,8}?(?:复函|造价函|函)"
    r"\s*[〔\[【（(［]\s*\d{4}\s*[〕\]】）)］]\s*\d+\s*号"
)
CHINESE = re.compile(r"[\u3400-\u9fff]+")
DATE = re.compile(
    r"\d{4}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*日"
    r"|\d+(?:\.\d+)?"
)


class Visible(HTMLParser):
    """Collect visible text; block tags become line breaks (same as check.py)."""

    BLOCK = ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = False
        self.images = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style"):
            self.hidden = True
        if tag == "img":
            self.images += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style"):
            self.hidden = False
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def visible(markup: str):
    parser = Visible()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts), parser.images


def compact(text: str) -> str:
    return "".join((text or "").split())


def split_head_body(raw: str):
    parts = BOUNDARY.split(raw, maxsplit=1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return "", raw


def normalize_ref(value: str) -> str:
    value = re.sub(r"\s+", "", value or "")
    value = re.sub(r"[\[【（(［]", "〔", value)
    value = re.sub(r"[\]】）)］]", "〕", value)
    return value


def title_terms(title: str) -> str:
    """Drop the ``争议案例分享(578)`` credit prefix from a title."""
    match = CASE_NO.search(title or "")
    return (title or "")[match.end():] if match else (title or "")


def extract_sections(lines, kind: str):
    """Return ``(section_heading, section_text)`` pairs.

    Numbered sharing articles remain whole documents.  Other replies (复函、咨询意见)
    with two or more top-level Chinese-numbered headings are split at every such
    heading; a heading does not have to contain ``关于``.  Each section ends at the
    next top-level numbered line, matching the acceptance checker's range.
    """
    if not lines:
        return [("", "")]
    if kind == "编号案例":
        return [("", "\n".join(lines))]
    numbered = [i for i, line in enumerate(lines) if NUMBERED.match(line)]
    if len(numbered) >= 2:
        sections = []
        for i in numbered:
            end = next(
                (j for j in range(i + 1, len(lines)) if NUMBERED.match(lines[j])),
                len(lines),
            )
            sections.append((lines[i], "\n".join(lines[i + 1:end])))
        return sections
    return [("", "\n".join(lines))]


def iter_tokens(text: str):
    """Chinese adjacent bigrams plus explicit date/number tokens.

    Keeping date/number tokens is how a query such as "6月12日" retains its
    time constraint.  A full date also emits its month and month-day forms so
    that "2021年6月12日" can match a query that only says "6月12日".
    """
    for run in CHINESE.findall(text or ""):
        for i in range(len(run) - 1):
            yield run[i:i + 2]
    for match in DATE.finditer(text or ""):
        token = re.sub(r"\s+", "", match.group(0))
        if not any(ch in token for ch in "年月日"):
            if len(token) >= 2:
                yield "D:" + token
            continue
        parts = re.match(
            r"(?:(\d{4})年)?(?:(\d{1,2})月)?(?:(\d{1,2})日)?", token
        )
        if not parts:
            continue
        year, month, day = parts.groups()
        emitted = set()
        if year:
            emitted.add(f"{year}年")
        if month:
            emitted.add(f"{month}月")
            if day:
                emitted.add(f"{month}月{day}日")
        if not emitted:
            emitted.add(token)
        for value in sorted(emitted):
            yield "D:" + value


def tokenize(text: str):
    from collections import Counter

    return Counter(iter_tokens(text))


def shingles(text: str, size: int = 3):
    value = compact(text)
    if not value:
        return set()
    if len(value) <= size:
        return {value}
    return {value[i:i + size] for i in range(len(value) - size + 1)}


def jaccard(left, right) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def containment(left, right) -> float:
    """Share of the smaller shingle set that also occurs in the larger one."""
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def shingle_fingerprint(text: str):
    """Store 3-gram shingles as sorted 64-bit hashes, not as source text."""
    values = sorted(
        {
            int.from_bytes(
                hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest(),
                "big",
            )
            for value in shingles(text)
        }
    )
    if not values:
        return b""
    return struct.pack(f"<{len(values)}Q", *values)


def unpack_fingerprint(blob):
    if not blob:
        return set()
    count = len(blob) // 8
    return set(struct.unpack(f"<{count}Q", blob))


def parse_page(path):
    """Parse one local HTML page into a plain record, never raising."""
    record = {
        "file": "",
        "title": "",
        "url": "",
        "kind": "其他",
        "case_no": "",
        "ref_no": "",
        "body_chars": 0,
        "chinese_chars": 0,
        "images": 0,
        "status": "ok",
        "error": "",
        "sections": [],
    }
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001 - a scan must continue past one bad file
        record["status"] = "parse_error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record

    try:
        head, body = split_head_body(raw)
        head_text, _ = visible(head)
        body_text, images = visible(body)
        lines = [line.strip() for line in body_text.splitlines() if line.strip()]

        url_match = re.search(r"原文链接\s*[：:]\s*(https?://[^\s<>]+)", head_text)
        if not url_match:
            url_match = re.search(r"原文链接\s*[：:]\s*(https?://[^\s<>]+)", body_text)
        url = url_match.group(1).strip() if url_match else ""

        title_match = re.search(r"<title\b[^>]*>(.*?)</title>", raw, re.I | re.S)
        if title_match:
            title = html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
        else:
            title = path.stem
        title = title or path.stem

        case_match = CASE_NO.search(title)
        if case_match:
            kind = "编号案例"
            case_no = case_match.group(1)
        elif "复函" in title:
            kind = "复函"
            case_no = ""
        else:
            kind = "其他"
            case_no = ""

        search_space = "\n".join([title, head_text, body_text])
        ref_match = REF_NO.search(search_space)
        credit_match = re.search(
            r"本案例.{0,30}?来源[于为：:]?(.{0,240})", body_text, re.S
        )
        if credit_match:
            credit_ref = REF_NO.search(credit_match.group(1))
            if credit_ref:
                ref_match = credit_ref
        ref_no = normalize_ref(ref_match.group(0)) if ref_match else ""

        body_join = "\n".join(lines)
        chinese_chars = sum(len(run) for run in CHINESE.findall(body_join))
        body_chars = len(compact(body_join))

        if not url:
            status = "missing_url"
        elif chinese_chars == 0 and images > 0:
            status = "image_only"
        elif chinese_chars == 0:
            status = "empty_body"
        elif chinese_chars < 100:
            status = "thin_body"
        else:
            status = "ok"

        record.update(
            title=title,
            url=url,
            kind=kind,
            case_no=case_no,
            ref_no=ref_no,
            body_chars=body_chars,
            chinese_chars=chinese_chars,
            images=images,
            status=status,
            sections=[
                {"section": section, "text": text}
                for section, text in extract_sections(lines, kind)
            ],
            lines=lines,
        )
    except Exception as exc:  # noqa: BLE001
        record["status"] = "parse_error"
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record
