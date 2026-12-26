"""用已有模型原答、参考争点和人工评语生成可离线打开的调试页。"""
import argparse
import hashlib
from html import escape
import json
from pathlib import Path
from m2.flow import ROOT
from m2.cards import extract_json_object


def read(path):
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def data(path):
    return json.loads(read(path) or "null")


def detail(title, value):
    if not value:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=2)
    return "<details><summary>"+escape(title)+"</summary><pre>"+escape(value)+"</pre></details>"


def render(batch):
    ref = data(ROOT/"验收/reference.json")
    notes = data(batch/"评语.json") or {}
    meta = data(batch/"批次说明.json") or {}
    model = meta.get("model") or "DeepSeek Harness（具体版本未提供）"
    comparison = data(batch/"对照批次.json") or "batch2-补跑1"
    source = batch.parent if (batch/"对照批次.json").is_file() else ROOT/"runs/m2"
    historical = data(source/comparison/"cards.json")
    baseline = {(row["id"],row["run"]):row for row in historical["runs"]}
    sections = []
    runs = []
    items = sorted(p for p in batch.glob("Q*-*") if p.is_dir())
    for path in items:
        q, run = path.name.split("-")
        expected = ref["checks"][q]
        final = data(path/"final.json")
        raw = read(path/"card-raw.txt")
        card = final or extract_json_object(raw)[0] or {}
        candidates = (data(path/"retrieval.json") or {}).get("candidates", [])
        index = (card.get("primary") or {}).get("rank")
        picked = candidates[index-1] if isinstance(index,int) and 1 <= index <= len(candidates) else {}
        target = expected["target"]
        hit = (picked and any(i["file"]==picked["file"] and i["section"]==picked["section"]
                  for i in ref["issues"].get(target, []))) if target else card.get("state")=="clarify"
        title = "待核" if not card else ("符合登记参照" if hit else "偏离登记参照")
        validation = "已生成" if final else "校验拦截或运行失败"
        parts = ["<article id='"+path.name+"'><h2>"+path.name+" · "+validation+"</h2>",
                 "<blockquote>"+escape("\n".join(data(path/"input.json")))+"</blockquote>",
                 "<p><b>首案</b>　"+title+"　"+escape(picked.get("file","无"))+"</p>"]
        for label, val in [("条件意见",card.get("argument")),("先追问",card.get("question")),
                           ("验收评语",notes.get(path.name)),("核对标准",expected["logic"])]:
            if val:
                parts.append("<p><b>"+label+"</b>　"+escape(val)+"</p>")
        if picked:
            quote = (card.get("primary") or {}).get("quote", "")
            source = picked["url"]
            parts.append("<blockquote>"+escape(quote)+"</blockquote><p>"+escape(picked["section"])+"　<a href='"+escape(source,quote=True)+"'>查看案例出处</a></p>")
        record = {"id": q, "run": int(run), "candidates": candidates, "card": final,
                  "model": model, "raw_reply": raw,
                  "prompt_sha256": hashlib.sha256(read(path/"card.txt").encode()).hexdigest()}
        if not final:
            record["error"] = data(path/"error.json") or "缺少完整卡"
        runs.append(record)
        old = baseline.get((q,int(run)),{})
        if (batch/"对照批次.json").is_file():
            parts.append(detail("上轮条件与主张", {k:(old.get("card") or {}).get(k) for k in ("condition","argument","question")}))
        parts.extend([detail("结构与引文校验", data(path/"error.json") or validation),
                      detail("阶段一 · 事实梳理原答", read(path/"facts-raw.txt")),
                      detail("阶段一 · 输入",read(path/"facts.txt")),
                      detail("阶段二 · 排序及出处", candidates),
                      detail("阶段二 · 实际提交材料",read(path/"card.txt")),
                      detail("阶段二 · 模型完整原答",raw),
                      detail("引文复核 · 原句选项",read(path/"quote-review.txt")),
                      detail("引文复核 · 模型选择",read(path/"quote-review-raw.txt")),
                      detail("交付结果卡",final),
                      detail("历史同题同次 · "+comparison,old.get("card") or old.get("error")),
                      "</article>"])
        sections.append("".join(parts))
    nav = " ".join("<a href='#"+p.name+"'>"+p.name+"</a>" for p in items)
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>完整出卡回归</title><style>
body{max-width:900px;margin:auto;padding:24px;font:16px/1.7 system-ui;color:#183735;background:#f6f8f6}article,header{background:white;border:1px solid #d8e1de;border-radius:10px;padding:20px;margin:16px 0}a,summary{color:#006554}a{display:inline-block;padding:4px}summary{cursor:pointer}pre,blockquote{white-space:pre-wrap;overflow-wrap:anywhere}pre{font:14px/1.6 system-ui}blockquote{border-left:3px solid #549585;padding:8px 15px;margin:10px 0;background:#f3f8f5}</style><header><h1>完整出卡回归</h1><p>逐题查看输入、两阶段原答、实际候选及验收。被拦截的草稿仅供调试。</p>"""+nav+"</header>"+"".join(sections)+"</html>"
    (batch/"cards.json").write_text(json.dumps({"stage":"card","runs":runs},ensure_ascii=False,indent=2),encoding="utf8")
    (batch/"逐题调试.html").write_text(html, encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch", type=Path)
    render(parser.parse_args().batch)

