# M1 整库检索实现

本目录只做本地检索：解析广东造价争议案例 HTML，建立可复用索引，按用户原话返回最多八个候选争点。运行阶段不读取 `验收/reference.json`。

## 依赖与入口

- Python 3.9+，仅标准库（`sqlite3`、`html.parser` 等），不安装依赖。
- 建库：`m1/build_index.py`
- 查询：`m1/query.py`
- 一键跑完建库、检索、验收核对并生成报告：`m1/run_m1.py`

原始资料只读，不复制。输出默认写到当前工作树的 `runs/m1/`。

**2026-12-15 index-fix-1（默认入口）**：`extract_sections` 对非编号复函/咨询意见按全部顶层中文序号标题切分（不再要求标题含“关于”；编号案例仍整篇为一个单元），修复长复函后半小节漏收。新索引 `runs/m1/index-fix-1/index.sqlite`（1401 争点 / 1091 文件）与新 scopes `runs/m1/index-fix-1/scopes.json` 已接入 `m2/flow.py`、`m3/server.py`、`验收/agent_flow.py`、`验收/negative_check.py` 默认入口；旧 `runs/m1/index.sqlite` 与 `runs/m1/neg-fix-1/scopes.json` 原样保留。八题 check 7/7、负样本-v2 污染 0/14、`m3.test_m3` 17/17；gate-v2 回放 12 份 final 逐字节相同（Q03 第6/7位候选顺序互换致其 card.txt 有差异）。详细对照见 [index-fix-1 报告](../runs/m1/index-fix-1/report.md)。

## 命令

在**本次工作树根目录**执行，并显式指定真实项目根：

```powershell
python m1/build_index.py --project-root "D:/Ai-workspace/广东造价争议案例助手"
python m1/query.py --project-root "D:/Ai-workspace/广东造价争议案例助手" `
  --index runs/m1/index.sqlite `
  --questions "D:/Ai-workspace/广东造价争议案例助手/验收/questions.json" `
  --out runs/m1/retrieval.json --trace runs/m1/trace.json
python "D:/Ai-workspace/广东造价争议案例助手/验收/check.py" `
  --source "D:/Ai-workspace/广东造价争议案例助手/广东省造价应用数据原始资料/04_争议案例/正文HTML" `
  --report "runs/m1/retrieval.json"
```

或：

```powershell
python m1/run_m1.py --project-root "D:/Ai-workspace/广东造价争议案例助手"
```

`--project-root` 也可用环境变量 `GD_CASE_ROOT` 提供；`--source` / `GD_CASE_SOURCE` 可覆盖资料目录。若 `python` 不可用，把命令中的 `python` 换成环境提供的 Python 绝对路径。

## 争点标签与小节互斥（neg-fix-1，默认启用）

`m1/scopes.py` 从候选标题与小标题取争点标签，标题和小标题都无信息时才回退正文；查询标签只从用户原话取。`m1/query.py --scopes` 在去重前过滤相邻争点，并对同一复函只保留命中查询具体争点的小节。不传 `--scopes` 时，检索行为与原版一致。

**默认建批入口。** `m2/flow.py` 与 `验收/agent_flow.py` 调用 `run_one` 前会经 `m2.flow.load_retrieval_scopes()` 自动加载 `runs/m1/neg-fix-1/scopes.json`，调用方无需再传开关。`验收/agent_flow.py` 在 `批次说明.json` 写 `retrieval_scopes`（`file`、`sha256`、`status`）；`m2/flow.py` 在每份答次目录写同名批次说明。缓存文件缺失时返回 `None` 并记录 `missing-fallback`，检索回退旧排序，不报错。`m2/cards.py prepare` 仍按原设计读 `runs/m1/retrieval.json`，八题候选与 gate-v1 逐题一致，未改提示。

```powershell
python -B m1/build_scopes.py --index runs/m1/index.sqlite `
  --source "广东省造价应用数据原始资料/04_争议案例/正文HTML" `
  --out runs/m1/neg-fix-1/scopes.json
python -B m1/query.py --project-root . --index runs/m1/index.sqlite `
  --out runs/m1/neg-fix-1/retrieval.json --trace runs/m1/neg-fix-1/trace.json `
  --scopes runs/m1/neg-fix-1/scopes.json
python -B -m 验收.negative_check --index runs/m1/index.sqlite `
  --scopes runs/m1/neg-fix-1/scopes.json `
  --json runs/m1/neg-fix-1/负样本基线.json
```

结果：负样本禁用出处污染 4/8 降到 0/8，期望出处 8/8；八题候选集合逐题未变，登记争点前八 7/7、首位 5/7。方法、逐条对照与已知失败见 [neg-fix-1 报告](../runs/m1/neg-fix-1/report.md)。

**默认入口接入验证（2026-12-05，不调用模型）。** 复用 gate-v1 的十二份 `facts-raw.txt` 只跑 `agent_flow cards` 阶段，十二份候选与 gate-v1 **逐位完全一致**（顺序、`file`、`section`、`aliases` 相同），十二份 `card.txt` 与 gate-v1 **逐字节相同**，也与 `runs/m1/neg-fix-1/retrieval.json` 同题候选一致；`验收/check.py --report runs/m1/neg-fix-1/retrieval.json` 为 **7/7**，`验收.negative_check --scopes` 为 **0/8**；缺失缓存回退另测通过。命令与输出见 [接入验证说明](../runs/m1/neg-fix-1/接入验证/说明.md)。`negative_check.py` 新增可选 `--spec`，默认仍读 `验收/负样本.json`。

**负样本冻结与 T1.3 基线（2026-12-09）。** 验收人于 2026-12-05 确认 N09 至 N14 全部保留，已与原 N01 至 N08 合并冻结为 `验收/负样本-v2.json`（`frozen: true`，14 条）。原 `验收/负样本.json` 原样保留，不改现有题目与禁用项。冻结后用 `python -B -m 验收.negative_check --spec 验收/负样本-v2.json --scopes runs/m1/neg-fix-1/scopes.json` 运行一次：14 条**禁用出处污染 0/14**，期望出处命中 **13/14**；唯一未命中为 N09（期望第 566 号未进前八，首位为珠海隧道复函第三节，非禁用出处）。结果只记录，未据此调参。逐条见 [负样本基线-v2.md](../runs/m2/负样本基线-v2.md)。

## 产物

| 文件 | 内容 |
| --- | --- |
| `runs/m1/sources.json` | 逐文件来源清单：相对路径、标题、真实 URL、文号/编号、正文状态、各争点小标题 |
| `runs/m1/scan_stats.json` | 扫描计数：总数、类型、缺链接、空正文、只有图片、解析失败、过短正文 |
| `runs/m1/index.sqlite` | 可复用索引：`files`（整篇）、`docs`（争点）、`terms`、`postings`、`file_postings`；正文只存三元组指纹，不存全文 |
| `runs/m1/index_manifest.json` | 索引中文档元数据与 BM25 参数 |
| `runs/m1/retrieval.json` | 按 `交付接口.md` 生成的 `stage=retrieval` 八题候选 |
| `runs/m1/trace.json` | 抽取前后题面、切分后前 60 位、去重后位次、整篇对照、同源合并记录 |
| `runs/m1/neg-fix-1/scopes.json` | 争点标签缓存：每条按标题+小标题取标签；默认建批入口自动加载 |
| `runs/m1/neg-fix-1/接入验证/` | 默认入口接入的离线 dry-run：十二份候选对照、`check.py` 与 `negative_check` 输出 |
| `验收/负样本-v2.json` | 冻结负样本集：N01 至 N14，2026-12-05 经验收人确认；原 `验收/负样本.json` 保留 |
| `runs/m1/report.md`、`runs/m1/复现说明.md`、`runs/m1/failures.md` | 检索报告、复现说明、失败明细 |

## 方法

1. **解析**：以第一条 `<hr>` 分出页头和正文；页头“原文链接”作为 `url`，`<title>` 作为标题。正文可见文本的换行规则与 `验收/check.py` 一致，保证候选的 `section` 能被核对器重新定位。
2. **切争点**：编号案例整篇为一个检索单元（`section=""`）。非编号复函若有两个及以上 `一、关于……` 小标题，按小标题切分；每个小标题的正文范围到下一个中文序号标题为止，与核对器一致。只有一个小标题的复函按整篇处理（`section=""`）。
3. **BM25**：标题（去掉 `争议案例分享(nnn)` 前缀）、小标题、正文的中文相邻双字，加日期/数字词项；`k1=1.2`、`b=0.75`。日期会同时生成“年”“月”“月日”粒度，例如正文 `2021年6月12日` 可被查询 `6月12日` 命中。
4. **去重**：先按 `(url, section)` 去重；同文号且争点正文三元组 Jaccard≥0.80（或较小集合重合度≥0.60）时合并。编号案例若引用某复函文号，且与复函某一争点重合，优先保留复函的小标题来源，整篇案例写入 `aliases`。
5. **候选**：去重后取前八；不足八条按实际条数返回。输入中的主体、动作、否定、时间不抽取、不改写，直接进入 BM25 词项。

## 与“整篇文档排名”的差异

旧基线把一份 HTML 当作一个排序单位；本版把多争点复函拆成独立争点，因此同一复函的不同争点可以分别进入前八，候选能直接给出小标题。`trace.json` 同时保留按整篇文档 BM25 的对照排名，便于判断拆分是否改变了结果。编号案例仍按整篇定位。

## 已知限制

- 纯字面 BM25，不处理同义改写、隐含否定和跨段指代；漏案会保留在 `trace.json` 的前 60 位中。
- 同源识别依赖文号抽取和正文相似度；没有文号或文号写在图片里的材料不会自动合并，需要人工复核。
- `section` 为空的候选是整篇定位，点到原文后仍需按标题找具体段落。
- 本目录不包含模型调用、结果卡或界面；这些属于 M2/M3。
