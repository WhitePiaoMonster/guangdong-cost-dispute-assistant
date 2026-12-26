"""生成一张带 Q02→Q07 回放数据的静态界面预览，便于截图检查。

运行：python -m m3.make_preview
输出：runs/m3/preview/ui-preview.html（不调用模型）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import m3.server as srv


def main() -> int:
    out = ROOT / "runs/m3/preview"
    out.mkdir(parents=True, exist_ok=True)
    srv.SESSIONS_DIR = out / "sessions"
    app = srv.App("replay")
    questions = json.loads((ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
    by_id = {q["id"]: q for q in questions}
    first = app.analyze(None, by_id["Q02"]["turns"])
    second = app.analyze(first["session_id"], by_id["Q07"]["turns"])
    if not second.get("ok"):
        raise SystemExit("预览回放失败：%s" % second.get("error"))
    preview = {"health": app.health(), "result": second}
    html = (ROOT / "m3/ui.html").read_text(encoding="utf-8")
    marker = "<script>\n(function () {"
    if marker not in html:
        raise SystemExit("未找到界面主脚本入口")
    payload = json.dumps(preview, ensure_ascii=False).replace("</", "<\\/")
    injected = '<script>window.__M3_PREVIEW__ = ' + payload + ";</script>\n" + marker
    html = html.replace(marker, injected, 1)
    target = out / "ui-preview.html"
    target.write_text(html, encoding="utf-8")

    library = app.library_search(q="土方运距", limit=6)
    library_preview = {
        "health": app.health(),
        "view": "library",
        "libraryStats": app.library_stats(),
        "libraryItems": library.get("items", []),
        "libraryTotal": library.get("total", 0),
        "libraryHasMore": library.get("has_more", False),
    }
    lib_payload = json.dumps(library_preview, ensure_ascii=False).replace("</", "<\\/")
    lib_html = (ROOT / "m3/ui.html").read_text(encoding="utf-8").replace(
        marker, '<script>window.__M3_PREVIEW__ = ' + lib_payload + ";</script>\n" + marker, 1
    )
    (out / "ui-library-preview.html").write_text(lib_html, encoding="utf-8")
    (out / "ui-preview-zoom.html").write_text(
        html.replace("</head>", "<style>body{zoom:.62;} .topbar{position:static;}</style>\n</head>", 1),
        encoding="utf-8",
    )
    print("已写入", target.relative_to(ROOT))
    print("已写入", (out / "ui-library-preview.html").relative_to(ROOT))
    print("首案", second["card"]["primary"]["rank"], "｜追问", second["card"]["question"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
