"""从原始八题启动独立回归。回归答案与参考库分开。"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from m2.flow import ROOT, Bridge, generate, save

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--bridge", required=True)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=False)
    questions = json.loads((ROOT/"验收/questions.json").read_text(encoding="utf-8-sig"))
    tasks = [(q, i) for i in range(1, 4) for q in questions if i == 1 or q["id"] in ("Q01", "Q02")]
    def lane(args):
        name, items = args
        bridge = Bridge(a.bridge)
        for q, i in items:
            folder = a.out/(q["id"]+"-"+str(i))
            try:
                generate(q["turns"], folder, bridge.ask)
                print(folder.name, "ok", flush=True)
            except Exception as exc:
                save(folder/"error.json", str(exc))
                print(folder.name, str(exc), flush=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lane, [("gd-case-m1", tasks[::2]), ("execute-smoke", tasks[1::2])]))

if __name__ == "__main__":
    main()

