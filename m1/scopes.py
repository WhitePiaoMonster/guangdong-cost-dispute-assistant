"""争点类型标签与小节互斥，用于检索层的负样本去污染。

标签只从候选自身的标题、小标题和正文判断，不读取验收参考答案，也不按
测试编号写规则。查询标签只从用户原话判断。冲突规则针对“同词不同争点”：

- 场内运输查询不返回场外弃置/卸土区推平案；
- 苗木迁移查询不返回土方弃置案；
- 泥浆外运、基坑支护、工程量偏差、土石分类查询各自排除相邻争点；
- 分气缸等设备新增单价查询不返回工法/定额适用案；
- 临时堆土场查询在同一复函内只保留堆土场小节，排除同文其他小节。

同一条目先看标题+小标题的标签；标题和小标题都无信息时（如只有工程名称
的复函），才回退到正文标签，避免正文里顺带出现的词把整篇错标。
"""
from __future__ import annotations

import json
from pathlib import Path

try:
    from .common import compact, parse_page, title_terms
except ImportError:  # direct script
    from common import compact, parse_page, title_terms

TAG_RULES = {
    "场内运输": ["场内运输", "场内运距", "工地范围内", "场内转运", "场内倒运", "红线范围内"],
    "场外弃置": ["土方", "余方弃置", "弃土", "弃渣", "卸土", "外运土方", "土方外运",
                "土方运输", "运距变化", "消纳费", "弃置运距", "红线外", "外运弃置",
                "土方回填利用", "取土点"],
    "卸土区推平": ["卸土区", "推平"],
    "苗木迁移": ["苗木迁移", "苗木运输", "迁移运费"],
    "泥浆外运": ["泥浆"],
    "基坑支护": ["基坑支护", "支护工程", "支护方案"],
    "土石分类": ["土、石分类", "土石分类", "土方类别", "土石方类型", "地质勘察报告", "地勘报告"],
    "临时堆土场": ["临时堆土", "堆土（渣）场", "堆土场", "弃渣场"],
    "工法变更": ["工法", "破岩", "机械破碎", "破碎机", "凿除", "炮锤", "潜孔钻", "爆破",
                "开挖方式", "施工工艺"],
    "定额子目": ["定额子目", "定额规格", "子目适用", "定额选择", "工作内容", "定额规定",
                "定额计价", "套用定额", "定额缺项"],
    "新增单价": ["新增单价", "新单价", "综合单价确定", "综合单价", "变更估价", "缺项",
                "组价", "类似项目", "项目特征不符"],
    "自行优化": ["自行优化", "方案优化", "优化施工方案", "重新组价", "扣款", "施工方案优化"],
    "项目特征变化": ["项目特征", "施工图纸与招标图纸", "中标综合单价", "原中标综合单价",
                    "施工条件已变", "施工图"],
    "工程量偏差": ["工程量偏差", "工程量增加", "超过15%", "偏差"],
    "分气缸设备": ["分气缸", "设备长度", "设备材质", "设备安装", "管道"],
}

# 查询中一旦出现，就按“具体争点”处理，可触发同文小节互斥的标签。
SPECIFIC = {"场内运输", "苗木迁移", "临时堆土场", "泥浆外运", "基坑支护",
            "分气缸设备", "工程量偏差", "土石分类", "项目特征变化", "自行优化"}


def tags_of(text: str) -> set:
    text = text or ""
    return {tag for tag, words in TAG_RULES.items() if any(word in text for word in words)}


def query_tags(text: str) -> set:
    tags = tags_of(text)
    # “场内运输”和“场外弃置”同时出现时，以查询明示的外运/弃置词为准；
    # 只说工地范围内倒运的，不把土方场外案带进来。
    if "场内运输" in tags and not any(word in text for word in ("外运", "弃置", "弃土", "弃渣")):
        tags.discard("场外弃置")
    return tags


def doc_key(file: str, section: str) -> str:
    return file + "\n" + (section or "")


def build_cache(docs, source_dir: Path):
    """Build ``{file\\nsection: [tags]}`` from the index docs and source HTML."""
    parsed = {}
    rows = {}
    for doc in docs.values():
        file = doc["file"]
        if file not in parsed:
            path = Path(source_dir) / file
            parsed[file] = parse_page(path) if path.is_file() else None
        head = "\n".join([title_terms(doc.get("title") or ""), doc.get("section") or ""])
        tags = tags_of(head)
        if not tags and parsed[file]:
            record = parsed[file]
            text = ""
            if doc.get("section"):
                target = compact(doc["section"])
                for section in record.get("sections", []):
                    if compact(section["section"]) == target:
                        text = section["text"]
                        break
            if not text:
                text = "\n".join(record.get("lines") or [])
            tags = tags_of(text)
        rows[doc_key(file, doc.get("section") or "")] = sorted(tags)
    return rows


def load_cache(path: Path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return data


def cache_tags(cache: dict, doc: dict) -> set:
    rows = cache.get("docs") or {}
    return set(rows.get(doc_key(doc["file"], doc.get("section") or ""), []))


def rerank(pre, docs, qtags, cache):
    """Drop candidates whose issue type conflicts with the query.

    Returns ``(kept_pre, drops)``.  Order is preserved; deduplication and the
    top-8 cut happen afterwards in :func:`m1.query.run_one`.
    """
    specific = qtags & SPECIFIC
    best = {}
    for entry in pre:
        doc = docs[entry["doc_id"]]
        ctags = cache_tags(cache, doc)
        for tag in specific:
            if tag in ctags:
                best.setdefault((doc["file"], tag), doc.get("section") or "")
    kept = []
    drops = []
    for entry in pre:
        doc = docs[entry["doc_id"]]
        ctags = cache_tags(cache, doc)
        reasons = []
        if "场内运输" in qtags and "场外弃置" in ctags and "场内运输" not in ctags:
            reasons.append("场内运输查询排除场外弃置")
        if "苗木迁移" in qtags and "场外弃置" in ctags and "苗木迁移" not in ctags:
            reasons.append("苗木迁移查询排除土方弃置")
        if "泥浆外运" in qtags and "场外弃置" in ctags and "泥浆外运" not in ctags:
            reasons.append("泥浆外运查询排除土方弃置")
        if "基坑支护" in qtags and "场外弃置" in ctags and "基坑支护" not in ctags:
            reasons.append("基坑支护查询排除土方弃置")
        if "分气缸设备" in qtags and ("工法变更" in ctags or "定额子目" in ctags) and "分气缸设备" not in ctags:
            reasons.append("设备新增单价查询排除工法/定额适用案")
        if "工程量偏差" in qtags and ("新增单价" in ctags or "自行优化" in ctags) and "工程量偏差" not in ctags:
            reasons.append("工程量偏差查询排除新增单价/方案优化案")
        if "土石分类" in qtags and "新增单价" in ctags and "土石分类" not in ctags:
            reasons.append("土石分类查询排除新增单价案")
        if "临时堆土场" in qtags and "场外弃置" in ctags and "临时堆土场" not in ctags:
            reasons.append("临时堆土场查询排除场外弃置案")
        for tag in specific:
            key = (doc["file"], tag)
            if tag in qtags and key in best and (doc.get("section") or "") != best[key] and tag not in ctags:
                reasons.append("同文小节保留“" + best[key] + "”")
        if reasons:
            drops.append({"file": doc["file"], "section": doc.get("section") or "",
                          "reasons": sorted(set(reasons))})
        else:
            kept.append(entry)
    return kept, drops
