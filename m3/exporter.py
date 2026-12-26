"""M3 结果卡导出：Markdown 与最小 DOCX（仅标准库）。

DOCX 使用 WordprocessingML 的直接格式，不依赖 python-docx。输出包含：
争点、首选案例与原句、省站逻辑、与本案差别、条件与主张、反驳、会上/会前、
最后一问、候选出处和免责声明。
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

DISCLAIMER = (
    "本结果卡由 AI 辅助生成，引文来自公开案例原文；请结合本项目合同、"
    "核减意见和原始资料复核后使用，不构成法律意见。"
)


def _text(value) -> str:
    return str(value or "").strip()


def _candidate(payload, ref):
    if not isinstance(ref, dict):
        return None
    rank = ref.get("rank")
    candidates = payload.get("candidates") or []
    if isinstance(rank, int) and 1 <= rank <= len(candidates):
        return candidates[rank - 1]
    return None


def _ref_block(payload, ref, label):
    if not isinstance(ref, dict):
        return []
    cand = _candidate(payload, ref)
    lines = [label]
    if cand:
        lines.append("案例：%s" % _text(cand.get("title")))
        if cand.get("section"):
            lines.append("争点：%s" % _text(cand.get("section")))
    lines.append("原文：%s" % _text(ref.get("quote")))
    if cand and cand.get("url"):
        lines.append("出处：%s" % _text(cand.get("url")))
    return lines


def card_to_markdown(payload: dict) -> str:
    card = payload.get("card") or {}
    candidates = payload.get("candidates") or []
    lines = ["# 广东造价争议案例助手 · 结果卡", ""]
    lines.append("生成时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M"))
    if payload.get("session_id"):
        lines.append("会话：%s / 第 %s 轮" % (payload.get("session_id"), payload.get("turn", "")))
    if payload.get("model"):
        lines.append("模型：%s" % payload.get("model"))
    lines += ["", "## 争点", "", _text(card.get("issue")), ""]
    if card.get("state") == "clarify":
        lines += ["## 目前能判断到这一步", "", _text(card.get("argument")), "",
                  "## 先问这一件事", "", _text(card.get("question")), ""]
    else:
        lines += ["## 首选参照", ""]
        lines += _ref_block(payload, card.get("primary"), "首选案例")
        lines += ["", "## 省站为什么这样判断", "", _text(card.get("logic")), "",
                  "## 与本案的关键差别", "", _text(card.get("difference")), "",
                  "## 可争取的主张", "", "成立条件：" + _text(card.get("condition")), "",
                  _text(card.get("argument")), ""]
        if card.get("analogy"):
            lines += ["## 补证后可参照的另一有利案例", ""]
            lines += _ref_block(payload, card.get("analogy"), "有利案例")
            lines += [""]
        lines += ["## 审核方可能反驳", "", _text(card.get("counter")), ""]
        if card.get("counter_source"):
            lines += _ref_block(payload, card.get("counter_source"), "反驳所依据的案例")
            lines += [""]
        lines += ["## 会上先问", "", _text(card.get("meeting")), "",
                  "## 会前先核", "", _text(card.get("check")), "",
                  "## 下一步只问一件事", "", _text(card.get("question")), ""]
    audit = card.get("audit") or {}
    if audit.get("missing_premise"):
        lines += ["待核前提：%s" % _text(audit.get("missing_premise")), ""]
    if candidates:
        lines += ["## 候选与依据", ""]
        for index, cand in enumerate(candidates, 1):
            lines.append("%d. %s" % (index, _text(cand.get("title"))))
            if cand.get("section"):
                lines.append("   - 争点：%s" % _text(cand.get("section")))
            if cand.get("url"):
                lines.append("   - 出处：%s" % _text(cand.get("url")))
        lines.append("")
    lines += ["---", "", DISCLAIMER, ""]
    return "\n".join(lines)


def safe_filename(name: str, suffix: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\s]+', "-", _text(name)).strip("-")
    name = name[:60] or "结果卡"
    return name + suffix


def _paragraph(text: str, bold: bool = False, size: int = 21, indent: int = 0,
               keep_next: bool = False) -> str:
    text = escape(_text(text))
    if not text:
        text = " "
    ppr = '<w:pPr>'
    if keep_next:
        ppr += "<w:keepNext/>"
    ppr += '<w:spacing w:after="80" w:line="320" w:lineRule="auto"/>'
    if indent:
        ppr += '<w:ind w:left="%d"/>' % indent
    ppr += "</w:pPr>"
    rpr = '<w:rPr><w:rFonts w:ascii="SimSun" w:eastAsia="宋体"/>'
    if bold:
        rpr += "<w:b/>"
    rpr += '<w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr>' % (size, size)
    return "<w:p>%s<w:r>%s<w:t xml:space=\"preserve\">%s</w:t></w:r></w:p>" % (ppr, rpr, text)


def _label_paragraph(label: str, text: str, size: int = 21) -> str:
    """加粗标签 + 正常正文：避免“成立条件：”这类长段整段加粗。"""
    fonts = '<w:rFonts w:ascii="SimSun" w:eastAsia="宋体"/>'
    size_xml = '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (size, size)
    bold_run = ('<w:r><w:rPr>%s<w:b/>%s</w:rPr><w:t xml:space="preserve">%s</w:t></w:r>'
                % (fonts, size_xml, escape(_text(label))))
    body = _text(text)
    normal_run = ('<w:r><w:rPr>%s%s</w:rPr><w:t xml:space="preserve">%s</w:t></w:r>'
                  % (fonts, size_xml, escape(body) if body else " "))
    ppr = '<w:pPr><w:spacing w:after="120" w:line="320" w:lineRule="auto"/></w:pPr>'
    return "<w:p>%s%s%s</w:p>" % (ppr, bold_run, normal_run)


def _heading(text: str, level: int = 1) -> str:
    size = 30 if level == 1 else 24
    return _paragraph(text, bold=True, size=size, keep_next=True)


def _quote(text: str) -> str:
    return _paragraph("“" + _text(text) + "”", size=21, indent=420)


def card_to_docx(payload: dict) -> bytes:
    card = payload.get("card") or {}
    candidates = payload.get("candidates") or []
    body = []
    body.append(_heading("广东造价争议案例助手 · 结果卡", 1))
    body.append(_paragraph("生成时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M"), size=18))
    if payload.get("session_id"):
        body.append(_paragraph("会话：%s / 第 %s 轮" % (payload.get("session_id"), payload.get("turn", "")), size=18))
    if payload.get("model"):
        body.append(_paragraph("模型：%s" % payload.get("model"), size=18))
    body.append(_heading("争点", 2))
    body.append(_paragraph(card.get("issue")))

    if card.get("state") == "clarify":
        body.append(_heading("目前能判断到这一步", 2))
        body.append(_paragraph(card.get("argument")))
        body.append(_heading("先问这一件事", 2))
        body.append(_paragraph(card.get("question")))
    else:
        body.append(_heading("首选参照", 2))
        primary = card.get("primary")
        cand = _candidate(payload, primary)
        if cand:
            body.append(_paragraph(cand.get("title"), bold=True))
            if cand.get("section"):
                body.append(_paragraph(cand.get("section"), size=18))
        if isinstance(primary, dict):
            body.append(_quote(primary.get("quote")))
            if cand and cand.get("url"):
                body.append(_paragraph("出处：%s" % cand.get("url"), size=18))
        body.append(_heading("省站为什么这样判断", 2))
        body.append(_paragraph(card.get("logic")))
        body.append(_heading("与本案的关键差别", 2))
        body.append(_paragraph(card.get("difference")))
        body.append(_heading("可争取的主张", 2))
        body.append(_label_paragraph("成立条件：", card.get("condition")))
        body.append(_paragraph(card.get("argument")))
        if card.get("analogy"):
            body.append(_heading("补证后可参照的另一有利案例", 2))
            analogy = card.get("analogy")
            cand2 = _candidate(payload, analogy)
            if cand2:
                body.append(_paragraph(cand2.get("title"), bold=True))
            body.append(_quote(analogy.get("quote")))
            if cand2 and cand2.get("url"):
                body.append(_paragraph("出处：%s" % cand2.get("url"), size=18))
        body.append(_heading("审核方可能反驳", 2))
        body.append(_paragraph(card.get("counter")))
        if card.get("counter_source"):
            body.append(_heading("反驳所依据的案例", 3))
            source = card.get("counter_source")
            cand3 = _candidate(payload, source)
            if cand3:
                body.append(_paragraph(cand3.get("title"), bold=True))
            body.append(_quote(source.get("quote")))
            if cand3 and cand3.get("url"):
                body.append(_paragraph("出处：%s" % cand3.get("url"), size=18))
        body.append(_heading("会上先问", 2))
        body.append(_paragraph(card.get("meeting")))
        body.append(_heading("会前先核", 2))
        body.append(_paragraph(card.get("check")))
        body.append(_heading("下一步只问一件事", 2))
        body.append(_paragraph(card.get("question")))

    audit = card.get("audit") or {}
    if audit.get("missing_premise"):
        body.append(_paragraph("待核前提：%s" % audit.get("missing_premise"), size=18))
    if candidates:
        body.append(_heading("候选与依据", 2))
        for index, cand in enumerate(candidates, 1):
            body.append(_paragraph("%d. %s" % (index, _text(cand.get("title"))), size=19))
            if cand.get("section"):
                body.append(_paragraph("争点：%s" % cand.get("section"), size=18, indent=210))
            if cand.get("url"):
                body.append(_paragraph("出处：%s" % cand.get("url"), size=17, indent=210))
    body.append(_paragraph("—" * 28, size=18))
    body.append(_paragraph(DISCLAIMER, size=17))

    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + "".join(body) +
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
        "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()
