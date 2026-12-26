"""M3 案例库：在本地 M1 索引上做检索、筛选和统计。

不重建索引，不调用模型。检索沿用 m1.query.run_one 的 BM25 排名，但放宽
到 60 个候选后再按类型、年份、专业筛选；无关键词时按日期倒序列出。
专业是标题/小标题的粗分标签，只用于浏览，不作为质量判定。
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path

from m1.query import load_index, run_one
from m2 import cards

SPECIALTY_RULES = [
    ("土方/弃置", ("土方", "弃土", "弃渣", "运距", "场内运输", "余方", "回填", "推平")),
    ("基坑/支护", ("基坑", "支护", "边坡", "降水")),
    ("桩基", ("桩", "灌注桩", "管桩", "搅拌桩")),
    ("混凝土/钢筋", ("混凝土", "钢筋", "模板", "预拌")),
    ("安装", ("安装", "管道", "电气", "给排水", "消防", "通风", "空调", "设备")),
    ("市政/路桥", ("市政", "道路", "桥梁", "隧道", "管网", "箱涵", "路基")),
    ("园林/绿化", ("园林", "绿化", "苗木", "种植")),
    ("装饰/幕墙", ("装饰", "幕墙", "精装", "涂料", "吊顶")),
    ("钢结构", ("钢结构", "钢构", "钢梁", "钢柱")),
    ("防水/屋面", ("防水", "屋面", "保温")),
    ("措施费", ("措施", "脚手架", "安全文明", "临时设施")),
    ("计价/定额", ("定额", "子目", "综合单价", "组价", "清单", "计价", "取费")),
]


def classify_specialties(title: str, section: str = "") -> list:
    text = (title or "") + " " + (section or "")
    labels = [label for label, words in SPECIALTY_RULES if any(word in text for word in words)]
    return labels or ["其他"]


def year_of(filename: str) -> str:
    name = Path(filename).name
    return name[:4] if len(name) >= 4 and name[:4].isdigit() else ""


class Library:
    def __init__(self, root: Path, index_path: Path):
        self.root = root
        self.index_path = index_path
        conn, meta, docs, files = load_index(index_path)
        try:
            self.meta = meta
            self.docs = docs
            self.files = files
            self.source_dir = cards.resolve_source_dir(root, meta)
        finally:
            conn.close()
        self.by_key = {}
        self.items = []
        for doc in docs.values():
            key = (doc.get("file", ""), doc.get("section", ""))
            self.by_key[key] = doc
            self.items.append({
                "file": doc.get("file", ""),
                "section": doc.get("section", ""),
                "title": doc.get("title", ""),
                "url": doc.get("url", ""),
                "kind": doc.get("kind", ""),
                "ref_no": doc.get("ref_no", ""),
                "case_no": doc.get("case_no", ""),
                "year": year_of(doc.get("file", "")),
                "specialties": classify_specialties(doc.get("title", ""), doc.get("section", "")),
            })
        self.items.sort(key=lambda item: item["file"], reverse=True)
        self._kind_counts = Counter(item["kind"] for item in self.items)
        self._year_counts = Counter(item["year"] for item in self.items if item["year"])
        self._specialty_counts = Counter(
            label for item in self.items for label in item["specialties"]
        )

    def stats(self) -> dict:
        years = [{"year": year, "count": count}
                 for year, count in sorted(self._year_counts.items(), reverse=True)]
        kinds = [{"kind": kind, "count": count}
                 for kind, count in self._kind_counts.most_common()]
        specialties = [{"label": label, "count": count}
                       for label, count in self._specialty_counts.most_common()]
        return {
            "total": len(self.items),
            "files": len({item["file"] for item in self.items}),
            "kinds": kinds,
            "years": years,
            "specialties": specialties,
        }

    def _light(self, base: dict) -> dict:
        file = base.get("file", "")
        section = base.get("section", "")
        title = base.get("title", "")
        return {
            "file": file,
            "section": section,
            "title": title,
            "url": base.get("url", ""),
            "kind": base.get("kind", ""),
            "ref_no": base.get("ref_no", ""),
            "case_no": base.get("case_no", ""),
            "year": base.get("year") or year_of(file),
            "specialties": base.get("specialties") or classify_specialties(title, section),
        }

    def _row(self, base: dict) -> dict:
        row = self._light(base)
        file = row["file"]
        section = row["section"]
        title = row["title"]
        snippet = ""
        path = self.source_dir / file
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8-sig", errors="replace")
                title = cards.html_title(raw, file)
                snippet = cards.section_text(raw, title, section, 360)
            except Exception:
                snippet = ""
        row["title"] = title
        row["snippet"] = snippet
        return row

    def search(self, q: str = "", kind: str = "", year: str = "", specialty: str = "",
               limit: int = 20, offset: int = 0) -> dict:
        try:
            limit = min(max(int(limit), 1), 50)
            offset = max(int(offset), 0)
        except (TypeError, ValueError):
            limit, offset = 20, 0
        q = (q or "").strip()
        if q:
            conn = sqlite3.connect(str(self.index_path))
            try:
                found, _trace = run_one(
                    conn, self.meta, self.docs, self.files,
                    {"id": "library", "turns": [q]}, None, limit=60,
                )
            finally:
                conn.close()
            rows = []
            seen = set()
            for candidate in found.get("candidates") or []:
                key = (candidate.get("file", ""), candidate.get("section", ""))
                if key in seen:
                    continue
                seen.add(key)
                base = self.by_key.get(key) or {
                    "file": key[0], "section": key[1], "url": candidate.get("url", ""),
                    "title": cards.title_from_filename(key[0]),
                    "kind": "", "ref_no": "", "case_no": "",
                }
                rows.append(self._light(base))
        else:
            rows = list(self.items)

        if kind:
            rows = [row for row in rows if row["kind"] == kind]
        if year:
            rows = [row for row in rows if row["year"] == year]
        if specialty:
            rows = [row for row in rows if specialty in row["specialties"]]
        total = len(rows)
        page = rows[offset:offset + limit]
        return {
            "query": q,
            "kind": kind,
            "year": year,
            "specialty": specialty,
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + limit < total,
            "items": [self._row(item) for item in page],
        }
