"""M3 模型后端：DeepSeek OpenAI 兼容接口与 gate-v2 回放。

两个后端都实现 ``ask(folder, stage, prompt)``，与 ``m2.flow.Bridge.ask``
保持同一调用约定：先把带固定前缀的完整提示写入 ``<stage>.txt``，再把模型
原始回复写入 ``<stage>-raw.txt``，最后解析出含 ``state`` 的 JSON 对象。

DeepSeek 后端用于真实交互；回放后端只用于界面演示和离线回归，它按题面
读取 ``runs/m2/gate-v2`` 中已评分的原答，不调用任何模型。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from m2 import cards
from m2.flow import ROOT, station_opinions

PROMPT_PREFIX = "请直接完成以下只读文本判断，仅返回所需 JSON，仅使用消息中的材料，无需访问工作目录。\n"

# 只用于实时出卡，不写入回放基线，也不改动 prompts/结果卡.txt 的冻结版本。
# 目的：当“改变原安排”已发生、但原因未知时，把最后一问从合同/清单原文
# 拉回到最可能改变首选的那项事实。条件写得很窄，避免影响其他题型。
LIVE_CARD_SUFFIX = """

实时补充规则（不改动回放基线）：
仅对 matched 卡，最后一问只问一个尚未回答、且最可能改变首选或结论的事实。若材料已表明施工方自行提出或各方同意改变原安排，但改变原因尚未说明，最后一问必须直接问为什么改变、由谁提出或依据什么指令，不得改问合同、招标清单、定额或项目特征的原文；这些材料核对写入 check。若改变原因已经明确，先按原规则核查原运输要求或原报价基准是否已有依据：原基准尚未明确的，先问该原要求的依据，不问生效日期或数量；原基准已有依据时，才问生效后受影响的可核实数量或指令生效时间。question 与 audit.missing_premise 必须指向同一事实。
工法适配题，question 必须同时写出实际工序和拟套子目两个对象，只问二者的工作内容差在哪；不要拆成先问实际工序是什么、再问拟套哪个子目，只问实际工序或机械配置不合格，audit.missing_premise 也必须写该二者的工作内容差异，不能只写实际工序。候选案例的具体工法、机具或工序只能用于解释案例，不得写进本项目的 condition、argument、difference 或 question，除非用户已明确提供；本项目一律用“实际工序”变量。项目特征变化题，question 只问哪一项变化实质影响原价，不要问全部差异清单。原计划改场题，问原运输要求（该去向）的依据，不要只问运距数值或运距依据。问数量时直接问该记录是多少或请提供该记录，不要问“是否已形成、能否提供”这种是非问。若 question 问原运输要求（原计划去向）的依据，audit.missing_premise 也必须写该依据，不得改写成合同变更估价条款或其他条件。引用会议纪要时只写纪要实际记载的内容；用户陈述的原计划、原报价或内部安排不得写成会议纪要记载。
输出前自检字段形状：counter 必须是字符串（审核方可能怎么反驳），counter_source 才是 {"rank":整数,"quote":"连续原句"}；不要把引文对象放进 counter。
counter 还必须写清举证责任：审核方主张运距包干、综合单价不调或扣款的，应由审核方以本项目合同条款、招标清单项目特征或对应核减行原文证明；不得把该举证写成施工方主张成立的条件。
状态与追问自检：若用户原话已给出具体争议事项、双方主张或审核方核减依据（合同、定额、计量规范、定额复函等），即使事实梳理草稿把 gap/question 写成“核减行原话”，也必须输出 matched，不得输出 clarify；clarify 仅限用户只知被审减、无法定位具体争议事项的情形。matched 的 question 与 audit.missing_premise 只写同一项尚未回答、会改变判断的事实；missing_premise 不得增加 question 未问的其他分支。
首选自检：优先从候选中选择与当前争点费用对象和争议类型相同的案例；不得仅因“都属于费用归属争议”就把不同费用类别、不同定额专业或不同争点的案例当作同类首选。确无同类候选时，在 difference 与 audit.primary_reason 明确写明“无同争点候选、仅为一般原则参照”，不得描述为事实相似；能够识别具体争点时仍须输出 matched 并给出条件意见。
判断首选与决定性动作时以用户原话为准，不因事实梳理草稿漏写原话中的某句而忽略该句（例如会议纪要记载的发包人指令或要求）。
论证一致性自检：argument 必须与 primary/logic 的省站结论同向。若 primary 的省站结论不利于施工方（例如按定额组价后计量规范仍将该项列入措施项目，或合同明确将争议项列入措施项目），不得把该案规则反过来写成支持施工方列入分部分项或增费的正面依据；只能在 condition 中写明合同另有不同约定或尚待核实的前提，并在 argument 中如实说明现有事实下施工方可争取的是核对合同原文、补充依据及相应风险，不得改变省站原意。
最后一问只问一个具体事实；不要把两个及以上待核事项写在同一问句里并列追问。
其他专业参照自检：本项目所属专业定额或动态调整文件未就争议事项明文规定，而同省其他专业定额或动态调整文件对同一施工工艺、同一费用对象已有明确计价口径时，不得仅以“跨专业”为由排除；应在 logic、condition 中写明该口径及其适用条件。
定额未明确不等于未包含：不得仅以“定额条文未作专项规定”“审核方未举出具体条文”为由，推定争议费用未包含在定额子目内或可另行计价；涉及安拆、措施、摊销类费用或成品、周转材料，应先核对定额章说明、子目工作内容及合同（含招标清单项目特征）；确无同争点候选的，写明“无同争点候选、仅为一般原则参照”，argument 只写待核事项和条件，不直接下“可单独计价”的结论。
临时结构材料自检：设计注明为临时结构、主体完工后拆除回收的成品或周转材料，不得以合同未约定摊销为由按采购价全额计入分部分项综合单价；应按经批准施工方案测算周转摊销（或按租赁）或列材料暂估价待结算确定。
台班费用构成自检：检修费、维护费属施工机具台班单价构成，不得另行扣减或折减；“维修费”不是台班单价独立科目，不得在台班单价之外另行计取；按定额子目组价时，管理费、利润按合同约定规则计取，不得以已下浮为由再单独剔除。
下浮基数自检：市场询价材料设备是否参与中标下浮，以合同约定的下浮基数与结算公式为准；约定建安费（或施工图预算）整体下浮的，询价价计入后应按下浮率计算，仅约定定额组价部分下浮或未约定的，不能当然下浮。
"""

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


def load_env_file(path: Path | str | None = None) -> None:
    """读取项目根目录的 .env；不覆盖已存在的环境变量。

    只支持简单的 KEY=VALUE 行，忽略空行和 # 注释，去掉成对引号。
    """
    env_path = Path(path) if path else ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


class BackendError(RuntimeError):
    """模型后端不可用或返回无法解析的内容。"""


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _parse(raw: str, stage: str):
    obj, error = cards.extract_json_object(raw)
    if error:
        raise BackendError("%s 阶段原答无法解析：%s" % (stage, error))
    return obj


def sanitize_optional_refs(card, prompt: str, folder: Path):
    """实时模型的保护层：只处理可选的 analogy / counter_source。

    - 引文能在原 rank 的省站意见中逐字定位：保留。
    - 只能在另一个候选逐字定位：把 rank 指到该候选。
    - 任何候选都定位不到：丢弃该可选引文，保留 counter/argument 正文。
    主案 primary 不在这里放宽；它仍由 m2.flow 的引文复核和校验严格处理。
    """
    if not isinstance(card, dict) or card.get("state") != "matched":
        return card
    visible = cards.visible_from_prompt(prompt)
    if not visible:
        return card
    paragraphs = {rank: station_opinions(text) for rank, text in visible.items()}
    actions = []
    # 模型偶尔把 counter 写成引文对象。counter 必须是审核方反驳的散文，
    # 引文对象应放进 counter_source；这里就地纠正，避免整张卡因形状失败。
    if isinstance(card.get("counter"), dict):
        bad = card["counter"]
        quote = bad.get("quote")
        rank = bad.get("rank")
        if not card.get("counter_source") and isinstance(quote, str) and quote and type(rank) is int:
            card["counter_source"] = {"rank": rank, "quote": quote}
        card["counter"] = "审核方可能反驳：" + (quote if isinstance(quote, str) and quote
                                                else "模型未给出具体反驳理由。")
        actions.append({"field": "counter", "action": "reshape",
                        "moved_to": "counter_source" if card.get("counter_source") else None})
    for key in ("analogy", "counter_source"):
        ref = card.get(key)
        if not isinstance(ref, dict):
            continue
        quote = ref.get("quote")
        rank = ref.get("rank")
        if not isinstance(quote, str) or not quote or type(rank) is not int:
            continue
        if any(quote in para for para in paragraphs.get(rank, [])):
            continue
        hits = [r for r, paras in paragraphs.items() if any(quote in para for para in paras)]
        if len(hits) == 1:
            ref["rank"] = hits[0]
            actions.append({"field": key, "action": "repoint", "from": rank,
                            "to": hits[0], "quote": quote})
        else:
            card[key] = None
            actions.append({"field": key, "action": "drop", "rank": rank, "quote": quote})
    if actions:
        (folder / "card-repaired.json").write_text(
            json.dumps({"actions": actions, "card": card}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return card


class DeepSeekBackend:
    """DeepSeek API，OpenAI 兼容的 chat/completions。"""

    channel = "DeepSeek API（OpenAI 兼容）"

    def __init__(self, api_key: str | None = None, base_url: str | None = None,
                 model: str | None = None, timeout: int = 240):
        load_env_file()
        self.api_key = (api_key or os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        self.base_url = (base_url or os.environ.get("DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.model = (model or os.environ.get("DEEPSEEK_MODEL") or DEFAULT_MODEL).strip()
        self.timeout = timeout
        self.model_label = "DeepSeek API · %s" % self.model
        if not self.api_key:
            raise BackendError(
                "未设置 DEEPSEEK_API_KEY。请在本机设置环境变量后重启服务，"
                "例如 PowerShell：$env:DEEPSEEK_API_KEY='sk-...'"
            )

    def _post(self, payload: dict) -> str:
        url = self.base_url + "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer " + self.api_key,
        })
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise _HTTPFailure(exc.code, detail)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise _HTTPFailure(0, str(exc))

    def _call(self, prompt: str) -> str:
        base = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "stream": False,
        }
        variants = [
            {**base, "max_tokens": 8192, "response_format": {"type": "json_object"}},
            {**base, "max_tokens": 8192},
            {**base, "max_tokens": 4096},
        ]
        last = None
        for attempt in range(3):
            for index, payload in enumerate(variants):
                try:
                    return self._post(payload)
                except _HTTPFailure as exc:
                    last = exc
                    if exc.status in (401, 403):
                        raise BackendError("DeepSeek API 鉴权失败（HTTP %s）：%s" % (exc.status, exc.detail[:500]))
                    if exc.status == 400 and index + 1 < len(variants):
                        continue
                    if exc.status == 429 or exc.status >= 500 or exc.status == 0:
                        break
                    raise BackendError("DeepSeek API 返回 HTTP %s：%s" % (exc.status, exc.detail[:800]))
            if attempt < 2:
                time.sleep(2 + attempt * 3)
        raise BackendError("DeepSeek API 调用失败：%s" % (last.detail[:800] if last else "未知错误"))

    def ask(self, folder: Path, stage: str, prompt: str):
        prompt = PROMPT_PREFIX + prompt
        if stage == "card":
            prompt += LIVE_CARD_SUFFIX
        _write(folder / (stage + ".txt"), prompt)
        raw = self._call(prompt)
        _write(folder / (stage + "-raw.txt"), raw)
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("error"):
            raise BackendError("DeepSeek API 返回错误：%s" % json.dumps(data["error"], ensure_ascii=False)[:500])
        if isinstance(data, dict):
            choices = data.get("choices") or []
            if not choices:
                raise BackendError("DeepSeek API 未返回 choices：" + raw[:500])
            choice = choices[0]
            content = (choice.get("message") or {}).get("content", "")
            if isinstance(content, list):
                content = "".join(str(part.get("text", "")) if isinstance(part, dict) else str(part)
                                  for part in content)
            if not str(content).strip():
                raise BackendError("DeepSeek API 返回空内容：" + raw[:500])
            if choice.get("finish_reason") == "length":
                raise BackendError("DeepSeek 输出被截断（finish_reason=length），请重试或缩短材料。")
            raw = str(content)
            _write(folder / (stage + "-raw.txt"), raw)
        obj = _parse(raw, stage)
        if stage == "card":
            obj = sanitize_optional_refs(obj, prompt, folder)
        return obj


class _HTTPFailure(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ReplayBackend:
    """按题面回放 gate-v2 已评分原答；不调用模型。"""

    channel = "回放（gate-v2 已评分卡）"

    def __init__(self, run_dir: Path | None = None):
        self.fixed_run_dir = Path(run_dir) if run_dir else None
        self.source_dir = None
        self.model_label = "回放 · gate-v2（非实时模型）"

    def resolve(self, turns):
        if self.fixed_run_dir is not None:
            return self.fixed_run_dir
        return replay_run_for_turns(turns)

    def ask(self, folder: Path, stage: str, prompt: str):
        prompt = PROMPT_PREFIX + prompt
        _write(folder / (stage + ".txt"), prompt)
        run_dir = self.fixed_run_dir
        if run_dir is None:
            # generate() 不会把 turns 传给 ask；由 server 在创建后端时绑定。
            raise BackendError("回放后端未绑定具体答次，请使用 ReplayBackend(run_dir=...)。")
        source = run_dir / (stage + "-raw.txt")
        if not source.is_file():
            if stage == "quote-review":
                raw = '{"state": "selection"}'
            else:
                raise BackendError("回放源缺少 %s：%s" % (stage + "-raw.txt", run_dir))
        else:
            raw = source.read_text(encoding="utf-8-sig")
        _write(folder / (stage + "-raw.txt"), raw)
        return _parse(raw, stage)


def replay_run_for_turns(turns) -> Path:
    """把一轮或多轮原话精确匹配到 gate-v2 的答次目录。"""
    questions = json.loads((ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
    wanted = [str(turn).strip() for turn in turns]
    for question in questions:
        if [str(turn).strip() for turn in question["turns"]] == wanted:
            run_dir = ROOT / "runs/m2/gate-v2" / (question["id"] + "-1")
            if run_dir.is_dir():
                return run_dir
    examples = "、".join(q["id"] for q in questions[:3])
    raise BackendError(
        "回放模式只支持验收题库中的原话，未匹配到当前输入。"
        "可先载入页面上的 Q02/Q07/Q06 示例；要分析任意案情，请设置 DEEPSEEK_API_KEY 后重启为实时模式。"
        "（示例题号：%s）" % examples
    )


def make_backend(name: str, **kwargs):
    """name: auto / deepseek / replay。"""
    load_env_file()
    name = (name or "auto").lower()
    if name == "replay":
        return ReplayBackend(kwargs.get("run_dir"))
    if name == "deepseek":
        return DeepSeekBackend(
            api_key=kwargs.get("api_key"),
            base_url=kwargs.get("base_url"),
            model=kwargs.get("model"),
            timeout=kwargs.get("timeout", 240),
        )
    if name == "auto":
        if (kwargs.get("api_key") or os.environ.get("DEEPSEEK_API_KEY") or "").strip():
            return DeepSeekBackend(
                api_key=kwargs.get("api_key"),
                base_url=kwargs.get("base_url"),
                model=kwargs.get("model"),
                timeout=kwargs.get("timeout", 240),
            )
        return ReplayBackend(kwargs.get("run_dir"))
    raise BackendError("未知后端：%s（可选 auto / deepseek / replay）" % name)
