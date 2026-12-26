"""复用同次已完成的只读事实梳理，逐题重新检索、调用模型出卡。"""
import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from m2 import cards
from m2.flow import Bridge, generate, save, ROOT


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("prior", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("bridge")
    parser.add_argument("--only", nargs="+", help="指定对照答次，例如 Q03-1 Q08-1")
    a = parser.parse_args()
    a.out.mkdir(parents=True, exist_ok=False)
    questions = json.loads((ROOT/"验收/questions.json").read_text(encoding="utf-8-sig"))
    def run(item):
        q, n = item
        folder = a.out/(q["id"]+"-"+str(n))
        prior = a.prior/folder.name
        worker = Bridge(a.bridge)
        def ask(path, stage, prompt):
            if stage == "facts" or (prior/"final.json").exists():
                src = prior/(stage+"-raw.txt")
                if src.is_file() and (prior/"input.json").read_bytes() == (path/"input.json").read_bytes():
                    raw = src.read_text(encoding="utf8")
                    obj, err = cards.extract_json_object(raw)
                    submitted = (prior/(stage+".txt")).read_text(encoding="utf8")
                    if not err and submitted.endswith(prompt):
                        (path/(stage+".txt")).write_text(submitted, encoding="utf8")
                        (path/(stage+"-raw.txt")).write_text(raw, encoding="utf8")
                        save(path/(stage+"-origin.json"), str(prior))
                        return obj
            return worker.ask(path, stage, prompt)
        try:
            generate(q["turns"], folder, ask)
            print(folder.name,"ok",flush=True)
        except Exception as exc:
            save(folder/"error.json",str(exc))
            print(folder.name,str(exc),flush=True)
    tasks = [(q,i) for i in range(1,4) for q in questions if i==1 or q["id"] in ("Q01","Q02")]
    if a.only:
        selected = set(a.only)
        tasks = [(q,n) for q,n in tasks if q["id"]+"-"+str(n) in selected]
        if len(tasks) != len(selected):
            parser.error("包含未登记的答次")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(run,tasks))

if __name__ == "__main__":
    main()

