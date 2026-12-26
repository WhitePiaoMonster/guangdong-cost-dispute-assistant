"""M3 材料抽取：txt / md / docx，PDF 为可选依赖。

docx 只用标准库 zipfile + ElementTree；PDF 需要本机安装 pypdf。
抽取结果只作为用户可编辑的输入，不自动提交分析。
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from xml.etree import ElementTree

MAX_FILE_BYTES = 10 * 1024 * 1024


class ExtractError(ValueError):
    pass


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractError("文本编码无法识别，请另存为 UTF-8 后重试")


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ExtractError("DOCX 缺少 word/document.xml，可能不是有效的 Word 文件")
            xml = archive.read("word/document.xml")
    except zipfile.BadZipFile:
        raise ExtractError("DOCX 文件损坏或不是有效的 ZIP 包")
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        raise ExtractError("DOCX 正文 XML 无法解析")
    paragraphs = []
    for paragraph in root.iter():
        if not str(paragraph.tag).endswith("}p"):
            continue
        texts = [node.text for node in paragraph.iter()
                 if str(node.tag).endswith("}t") and node.text]
        if texts:
            paragraphs.append("".join(texts))
    return "\n".join(paragraphs)


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        raise ExtractError(
            "未安装 PDF 支持。请先运行「安装PDF支持.bat」，或把 PDF 内容复制到输入框；"
            "也可以把 PDF 另存为 DOCX 后上传。"
        )
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:
        raise ExtractError("PDF 读取失败：%s" % exc)
    text = "\n".join(pages).strip()
    if not text:
        raise ExtractError("PDF 没有可抽取的文字，可能是扫描件；请复制文字或使用 OCR 后再试。")
    return text


def extract_text(filename: str, data: bytes) -> str:
    if not data:
        raise ExtractError("文件为空")
    if len(data) > MAX_FILE_BYTES:
        raise ExtractError("文件超过 10 MB，请拆分或只上传相关页")
    suffix = Path(filename or "").suffix.lower()
    if suffix in (".txt", ".md", ".markdown"):
        text = _decode_text(data)
    elif suffix == ".docx":
        text = _docx_text(data)
    elif suffix == ".pdf":
        text = _pdf_text(data)
    elif suffix == ".doc":
        raise ExtractError("暂不支持旧版 .doc，请在 Word 中另存为 .docx 后上传")
    else:
        raise ExtractError("暂不支持该格式；可上传 .txt、.md、.docx 或 .pdf")
    text = text.replace("\x00", "").strip()
    if not text:
        raise ExtractError("没有抽取到文字，请检查文件内容")
    return text
