"""Render the M1 retrieval report and reproduction notes from actual outputs."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def cell(value) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(cell(value) for value in row) + " |")
    return "\n".join(lines)


def failure_lines(check_text: str):
    if not check_text:
        return []
    keys = ("未命中", "待复核", "验收失败", "运行失败", "Traceback", "Error")
    return [
        line.strip()
        for line in check_text.splitlines()
        if line.strip() and any(key in line for key in keys)
    ]


def generate(out_dir: Path, root: Path, source: Path, stats, trace, check_text,
             check_code, commands):
    retrieval = load_json(out_dir / "retrieval.json", {"runs": []}) or {"runs": []}
    queries = {item["id"]: item for item in (trace or {}).get("queries", [])}
    generated = utc_now()
    candidate_counts = [
        f"{run.get('id')}:{len(run.get('candidates') or [])}"
        for run in retrieval.get("runs", [])
    ]

    lines = [
        "# 广东造价争议案例助手 M1 检索报告",
        "",
        f"- 生成时间：{generated}",
        f"- 项目根：`{root}`",
        f"- 资料目录：`{source}`",
        f"- 检索方式：{retrieval.get('method', '')}",
        f"- 候选条数：{'，'.join(candidate_counts) or '无'}",
        "",
        "## 一、扫描与正文可用性",
        "",
        table(
            ["指标", "数量"],
            [
                ["HTML 文件总数", stats.get("total_files", 0)],
                ["编号案例", stats.get("kind_counts", {}).get("编号案例", 0)],
                ["复函", stats.get("kind_counts", {}).get("复函", 0)],
                ["其他材料", stats.get("kind_counts", {}).get("其他", 0)],
                ["有原文链接", stats.get("url_ok", 0)],
                ["缺原文链接", stats.get("url_missing", 0)],
                ["正文为空", stats.get("status_counts", {}).get("empty_body", 0)],
                ["只有图片", stats.get("status_counts", {}).get("image_only", 0)],
                ["解析失败", stats.get("status_counts", {}).get("parse_error", 0)],
                ["正文过短(<100汉字)", stats.get("status_counts", {}).get("thin_body", 0)],
                ["进入索引的文件", stats.get("indexed_files", 0)],
                ["进入索引的争点文档", stats.get("indexed_documents", 0)],
                ["同源重复文档", stats.get("duplicate_documents", 0)],
                ["正文汉字总数", stats.get("total_chinese_chars", 0)],
            ],
        ),
        "",
        "## 二、方法与本次切分口径",
        "",
        "1. **解析**：只读本地 HTML；以第一条 `<hr>` 分出页头和正文，页头“原文链接”作为 `url`，"
        "`<title>` 作为标题。正文可见文本的换行规则与 `验收/check.py` 一致。",
        "2. **争点切分**：编号案例整篇作为一个检索单元，`section` 为空；"
        "复函若出现两个及以上 `一、关于……` 小标题，则逐小标题切为独立检索单元，"
        "`section` 保存该小标题原文，正文范围到下一个中文序号标题为止（与核对器一致）。"
        "其余文章整篇处理。",
        "3. **排序**：标题、争点小标题和正文的中文相邻双字，加日期/数字词项，"
        "按 BM25（k1=1.2，b=0.75）打分；标题只计一次，编号前缀不计入。",
        "4. **去重**：先按 `(url, section)` 去重；再对同文号且争点正文三元组 "
        "Jaccard≥0.80 的文档合并，保留高分来源，另一来源写入 `aliases`。"
        "文号相同但正文相似度不足的不合并。",
        "5. **未使用参考答案**：建库与检索只读题库的 `id` 和 `turns`，不读取 "
        "`验收/reference.json`；参考文件只由随后的 `验收/check.py` 读取。",
        "",
        "## 三、八题候选排名",
        "",
    ]

    for run in retrieval.get("runs", []):
        qid = run.get("id")
        query = queries.get(qid, {})
        lines.append(f"### {qid}")
        lines.append("")
        turns = query.get("turns") or []
        if turns:
            lines.append("输入：")
            for index, turn in enumerate(turns, start=1):
                lines.append(f"{index}. {turn}")
            lines.append("")
        rows = []
        for rank, candidate in enumerate(run.get("candidates") or [], start=1):
            score = ""
            for item in query.get("post_dedup", []):
                if item.get("rank") == rank:
                    score = f"{item.get('score'):.4f}"
                    break
            rows.append(
                [
                    rank,
                    score,
                    candidate.get("file", ""),
                    candidate.get("section") or "（整篇）",
                    candidate.get("url", ""),
                ]
            )
        if rows:
            lines.append(table(["位次", "分数", "文件", "争点小标题", "原文链接"], rows))
        else:
            lines.append("本次没有得分大于 0 的候选。")
        if query.get("merge_log"):
            lines.append("")
            lines.append("同源合并：")
            for merge in query["merge_log"]:
                lines.append(
                    f"- 保留 `{merge['kept']}`，合并 `{merge['merged']}`"
                    f"（{merge['ref_no']}，{merge['reason']}）"
                )
        lines.append("")
        whole = query.get("whole_doc") or []
        if whole:
            lines.append(
                "整篇文档对照（同一查询按整篇聚合）："
                + "；".join(
                    f"{item['rank']}. {item['file']}" for item in whole[:3]
                )
            )
            lines.append("")

    lines += [
        "## 四、机器核对",
        "",
        f"`验收/check.py --report runs/m1/retrieval.json` 退出码：`{check_code}`"
        "（0=所检项目通过，1=格式或出处错误，2=有待复核命中/首选）。",
        "",
        "```text",
        (check_text or "未运行 check.py。").strip(),
        "```",
        "",
        "## 五、失败与待复核",
        "",
    ]
    failures = failure_lines(check_text or "")
    if failures:
        lines.extend(f"- {line}" for line in failures)
    else:
        lines.append("- 核对器没有报告未命中或格式错误；业务口径仍以验收人复核为准。")

    bad = [
        (record.get("status"), record.get("file"))
        for record in (load_json(out_dir / "sources.json", {}) or {}).get("files", [])
        if record.get("status") in ("parse_error", "missing_url", "empty_body", "image_only")
    ]
    if bad:
        lines.append("")
        lines.append("正文异常文件：")
        for status, name in bad[:50]:
            lines.append(f"- `{status}` `{name}`")
        if len(bad) > 50:
            lines.append(f"- 其余 {len(bad) - 50} 条见 `sources.json`。")

    lines += [
        "",
        "## 六、复现命令",
        "",
        "```powershell",
        *commands,
        "```",
        "",
        "## 七、说明与限制",
        "",
        "- 本版按争点小标题排序，同一复函的不同争点可以分别进入候选；整篇排名只作为对照，"
        "不再作为最终候选单位。",
        "- 编号案例没有小标题字段，定位到整篇；点开原文需再按标题找到具体段落。",
        "- 同源合并只使用文号和正文相似度，不把“文号相同”本身当作同一事项。",
        "- BM25 为字面检索：对同义改写、隐含否定和跨段指代可能漏召回；"
        "本次失败明细保留原始位次，供下一版对照。",
        "- 未复制任何原始资料；索引只保存相对文件名、链接、标题、小标题和正文三元组指纹，"
        "不保存原文全文。",
        "",
    ]

    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")

    repro = [
        "# M1 复现说明",
        "",
        f"- 生成时间：{generated}",
        f"- Python：见运行日志；仅使用标准库（sqlite3、html.parser 等）。",
        f"- 项目根：`{root}`",
        f"- 资料目录：`{source}`",
        f"- 输出目录：`{out_dir.resolve()}`",
        "",
        "## 命令（在本次工作树根目录执行）",
        "",
        "```powershell",
        *commands,
        "```",
        "",
        "## 产物",
        "",
        "- `runs/m1/sources.json`：逐文件来源清单（相对路径、标题、真实 URL、文号/编号、正文状态）。",
        "- `runs/m1/scan_stats.json`：扫描计数（总数、类型、空正文、图片、解析失败等）。",
        "- `runs/m1/index.sqlite`：可复用检索索引（争点文档、整篇文档、词项与倒排表）。",
        "- `runs/m1/index_manifest.json`：索引中文档元数据与建立参数。",
        "- `runs/m1/retrieval.json`：按交付接口生成的八题候选。",
        "- `runs/m1/trace.json`：抽取前后题面、切分后前 30 位、去重后位次、整篇对照与合并记录。",
        "- `runs/m1/report.md`：本次检索报告。",
        "- `runs/m1/check_output.txt`：`验收/check.py` 原始输出（如已运行）。",
        "",
        "## 复跑",
        "",
        "重新建库后再检索即可；索引和报告都可覆盖。检索阶段不会读取 `验收/reference.json`，"
        "该文件只在最后一步 `check.py` 中由验收脚本读取。",
        "",
    ]
    (out_dir / "复现说明.md").write_text("\n".join(repro), encoding="utf-8")
    (out_dir / "failures.md").write_text(
        "# 失败与待复核明细\n\n"
        + (("\n".join(f"- {line}" for line in failures)) if failures else "- 无机器报告的未命中。")
        + "\n",
        encoding="utf-8",
    )
    return failures
