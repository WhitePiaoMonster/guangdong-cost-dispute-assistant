# M3 用户原型 · 本地网页

M3 是供施工方工经人员使用的单机工作台：在浏览器里输入一条核减争议，得到带省站案例、条件性主张、会上/会前动作和最后一问的结果卡；同时可以查案例库、收藏、重开历史会话、上传材料、导出 Word/打印，并给结果卡留反馈。工经人员可直接看根目录 [使用说明](../使用说明.md)。

网页背后仍是 M2 的同一套提示、检索和校验。模型通道有两种：

| 通道 | 用途 | 需要 |
| --- | --- | --- |
| DeepSeek API | 实时分析任意案情 | 项目根目录 `.env` 中的 `DEEPSEEK_API_KEY` |
| gate-v2 回放 | 界面演示、离线验收，不调用模型 | 无；只支持验收题库原话 |

## 一键启动（Windows）

双击项目根目录的 `启动M3.bat`。脚本会：

1. 查找可用的 Python 3.8 以上版本（项目内 `runtime\python.exe`、`python-path.txt`、`py -3.13` 至 `py -3.8`、`python`、`python3` 会依次尝试）；
2. 读取项目根目录 `.env`；
3. 有 `DEEPSEEK_API_KEY` 时用实时模式，没有时自动回放；
4. 启动本机服务并打开实际地址（默认 `http://127.0.0.1:8765/`）。若 8765 已被占用（另一个助手窗口或别的程序），先用连接探测发现占用，再自动尝试后续端口（8766…最多 10 个），在窗口里显示“已自动改用 …”和实际地址，浏览器也打开实际地址；只有 10 个端口都不可用才提示启动失败（无 Python traceback）。

关闭命令行窗口即停止服务。关闭后重新双击会回到 8765（TIME_WAIT 残留不会被误判为占用）。

如果提示找不到 Python 或版本过低，从 python.org 安装 Python 3.8 以上（推荐 3.12）。电脑上有多个 Python 时，启动脚本会自动选择 3.8 以上的版本；也可以用项目根目录的 `python-path.txt` 指定解释器完整路径。

上传文字版 PDF 需要可选的 `pypdf`。双击 `安装PDF支持.bat` 安装；不装也能上传 `.txt`、`.md`、`.docx`。扫描版 PDF 仍需先 OCR。

也可以手动运行：

```powershell
python -m m3.server --backend auto --open
python -m m3.server --backend deepseek --open
python -m m3.server --backend replay --open
python -m m3.server --backend deepseek --check
```

## 配置

推荐把 key 放在项目根目录 `.env`，M3 启动时自动读取（不覆盖已存在的环境变量）：

```text
DEEPSEEK_API_KEY=sk-...
```

`.env` 已加入 `.gitignore`，不要提交或发给他人。也可以临时用 PowerShell 设置：

```powershell
$env:DEEPSEEK_API_KEY = 'sk-...'
python -m m3.server --backend deepseek --open
```

可选环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 无 | 必填；不要写进代码或提交到仓库 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容地址；可换成代理或兼容网关 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名；使用 `deepseek-reasoner` 时也读取 `message.content` |

## 界面与功能

- **工作台**：左栏按轮次保存用户原话；右栏显示争点、首选案例、省站逻辑、与本案差别、可争取主张、审核方反驳、会上先问、会前先核、最后一问。
- **案例库**：在本地 M1 索引上按关键词检索，按类型、年份、专业筛选；显示原文出处和小标题，可收藏，可打开原文抽屉。完整本地索引共 1,401 个争点 / 1,091 份文件。
- **收藏**：本机保存，可取消；案例库和结果卡候选共用同一份收藏。跨实例写入在跨进程文件锁内重新读取磁盘最新列表后原子写回，不会互相覆盖（Linux 已测；Windows `msvcrt` 单进程写路径已由 2026-12-20 实机自检跑通，两窗口共享数据目录的跨进程竞争仍待按 3b 验证）。
- **历史会话**：按最近更新列出，可重开、重命名、归档/恢复；分析完成后自动保存。归档把会话移到 `runs/m3/sessions-archive/`（历史抽屉“已归档”可恢复，审计记录写 `sessions-archive/index.jsonl`）；“彻底删除”只对已归档会话开放，需二次确认（先确认对话框、再输入“删除”两个字，服务端还要求 `confirm="永久删除"`）。正在分析中的会话拒绝归档/删除（409）。
- **材料上传**：支持 `.txt`、`.md`、`.docx`；安装 `pypdf` 后支持文字版 `.pdf`。抽取结果进入输入框，可编辑后再分析。
- **交付**：导出 Word（最小 OOXML DOCX）、Markdown；打印/存 PDF；复制全文。打印样式会隐藏界面 chrome，并保留原文 URL。
- **反馈**：结果卡下方“有用/需修正”，写入 `runs/m3/feedback.jsonl`。
- **质量基线**：显示 gate-v2 的 C1–C5 12/12、T4 结果和实时批次 live-batch-10 的 12/12，并注明评分边界。

回放模式只接受 `验收/questions.json` 里的原话；自己输入任意案情会提示切换实时模式。回放不产生模型费用。

## 质量口径

- gate-v2 十二份 C1–C5 均 12/12，见 [完整验收](../runs/m2/gate-v2/验收结果.md)。
- M3 回放批次 `runs/m3/replay-2` 把 gate-v2 十二份原答逐份跑过 M3 管线，十二份 `card.txt` 和 `final.json` 与 gate-v2 逐字节相同；最终代码又跑 `replay-3`，仍逐字节一致。索引改为 `index-fix-1` 后（1401 争点 / 1091 文件），`runs/m3/index-fix-replay-1` 十二份 `final.json` 仍与 gate-v2 逐字节一致，仅 Q03-1 `card.txt` 因第 6/7 位候选互换不同（已知）；`ui-fix-1` 后的 `runs/m3/ui-fix-1/replay-check` 与 `index-fix-replay-1` 逐项哈希一致。
- **实时批次（最新）`runs/m3/live-batch-10`**：DeepSeek `deepseek-chat`，index-fix-1 + prompt-fix-3 最终版，Q01、Q02 各三次、Q03–Q08 各一次；机器 T0 五项 12/12、首案 11/11、澄清 1/1；人工 C1–C5 12/12，整卡全过 12/12，零容忍 0，`metrics.py --gate` 通过。见 [实时验收](../runs/m3/live-batch-10/验收结果.md)。此前 prompt-fix-1 最终版 `live-batch-7`、prompt-fix-2 最终版 `live-batch-8` 同为 12/12；`live-batch-6`（facts 阶段试加规则，T1 首案 10/11 未过）与 `live-batch-9`（“省站口径校准自检”导致 Q02 条件夹入包干抗辩，已撤回）为试错批次，仅作历史保留。
- 实时出卡在冻结提示末尾追加 `LIVE_CARD_SUFFIX`（只用于 DeepSeek 的 `card` 阶段），不修改 `prompts/结果卡.txt` 和 `m2/flow.py`，不影响回放。prompt-fix-1（状态与追问/首选自检）、prompt-fix-2（论证一致性/一问一项）、prompt-fix-3（其他专业参照/定额未明确不等于未包含/临时结构材料/台班费用构成/下浮基数，共 5 条最终版）均只改 `LIVE_CARD_SUFFIX`；各批报告见 `runs/m3/prompt-fix-1|2|3/report.md`。`ui-fix-1` 未改 `m3/backends.py`、`m2/flow.py` 与 `prompts/结果卡.txt`，本批 12/12 继续对应当前提示版本。
- 实时后端对 `analogy` / `counter_source` 有保护层：引文能逐字定位就保留，只能落到另一个候选就修正 `rank`，都找不到就丢弃该可选引文并写 `card-repaired.json`；模型把 `counter` 写成引文对象时，`sanitize_optional_refs` 会改写为反驳文字并把引文移入 `counter_source`；`primary` 始终严格校验。
- **真实争议走查**：`runs/m3/real-walk-1`（原走查，发现 4 个问题）→ `runs/m1/index-fix-1`（长复函后半小节进索引）→ `prompt-fix-1` / `prompt-fix-2` → `runs/m3/real-walk-3`（4/4 轮 matched，8 条引文逐字命中，导出 200）。两份脱敏输入（某轨道交通工程围护结构临时支撑、大型机械进出场费）由项目执行者整理，非 T5 盲测；case-01 首选对题性与 case-02 首选口径仍待资深造价人员确认。
- **混合盲测预演 `runs/m3/blind-set-1`（B-syn，不是规范 v1 正式 T5）**：30 题 = 15 条真实函件脱敏题 + 15 条第三方合成题；省站 AI 系统 30 题线上答疑作为“省站结论”参照（`aiblind/省站AI答复-全30题.md`）。`run-live-3`（prompt-fix-3）：30/30 matched，T0 30/30，T5.4 合成题 recall@8 14/15、首位命中 14/15；省站 AI 对照评分（执行者非盲对照，非 T5.1–T5.3）：方向同向 96.7%、综合完全 13/基本 12/部分 4/不匹配 1（仅 BS09），均分 **3.20/4**（run-live-1 为 2.87）。**该 30 题已被用于提示调优，不再是未接触的盲测集**；正式 T5 仍需 20–50 个新的真实脱敏争议与两名独立资深标注/评分人员。详见 [blind-set-1 说明](../runs/m3/blind-set-1/README.md)。
- 当前质量记录是开发集、非盲评，评分人为开发人本人，`blind:false`，无第二名评分人，未计算 Cohen's kappa；结论只作回退信号。实时模型有随机性，换模型、改温度、改提示或改检索后必须另建批重跑，不能沿用 live-batch-10 的 12/12。

## 目录

```
m3/
  server.py        本地 HTTP 服务、会话、分析、原文、案例库、收藏、上传、导出、质量端点（跨实例写操作走文件锁）
  filelock.py      跨进程排他文件锁（POSIX fcntl / Windows msvcrt，标准库，Python 3.8+）
  backends.py      DeepSeek API 客户端 + gate-v2 回放后端 + 实时卡片保护层
  ui.html          单文件界面（内联 CSS/JS）
  library.py       案例库检索、筛选、统计
  extract.py       txt/md/docx/pdf 材料抽取
  exporter.py      Markdown / 最小 DOCX 导出
  regress.py       十二份回放回归，逐份比对 gate-v2
  smoke.py         单题实时/回放冒烟，保留实际原答
  live_batch.py    实时十二份批次（Q01/Q02 各三次，Q03–Q08 各一次）
  test_m3.py       后端 mock、.env、回放、案例库、收藏、会话、上传、导出、反馈测试
  make_preview.py  生成带 Q02→Q07 回放数据的静态预览
  quality.json     界面“质量基线”读取的评分摘要
runs/m3/
  sessions/        每次分析的输入、提示、原答、检索、校验、最终卡（运行时数据）
  sessions-archive/ 归档会话（运行时数据；index.jsonl 记录 archive/restore/delete 审计）
  .locks/          跨进程文件锁（store.lock、sessions/<id>.lock；运行时数据，不进入交付包）
  replay-2/ replay-3/   早期回放验收（gate-v2 逐字节一致）
  index-fix-replay-1/   index-fix-1 索引后的回放回归（12 份 final 同 gate-v2，Q03-1 card.txt 已知差异）
  live-batch-5/    早期实时验收（旧索引）
  live-batch-7/8/10/    实时十二份验收（prompt-fix-1 / 2 / 3 最终版；最新为 live-batch-10）
  live-batch-6/9/  试错批次（保留，不用于结论）
  real-walk-1/3/   真实脱敏争议走查（含 verify_walk.py）
  prompt-fix-1/2/3/    提示修复批报告、修改前后哈希与旧代码
  blind-set-1/     混合盲测预演（B-syn，非正式 T5）：题面、标注、省站 AI 答复、run-live-1/3
  ui-fix-1/        界面/交付/健壮性修复批报告、旧代码、修改前后哈希、replay-check
  ui-fix-2/        端口自动换端口 + DOCX 排版修复批报告、旧代码、端口实测、replay-check
  delivery-walk-1/ 第一轮真实用户路径走查（jsdom 驱动真实 HTTP 服务；工具、结果与导出样例）
  delivery-walk-2/ 技术收口走查（端口实测、DOCX→PDF→PNG 渲染、Windows 实机检查清单、会话删除方案、运行时数据核查）
  blind-set-2/     正式 T5 盲测准备包（工具/模板/规范；等待新素材与两名资深评分人；未建集；含裁决表无头浏览器验证）
  blind-set-2-fix-1/ 裁决表模板打印样式修复批（@media print；无头 Chromium 重出 PDF 证据；标注表打印问题记录）
  blind-set-2-fix-2/ 标注表模板修复批（@media print 全题打印、动态题数/进度；20 条虚拟题 22/22 + PDF 14/14）
  concurrency-fix-1/ 跨实例并发安全批（filelock、收藏锁内重读+原子写、归档/审计/反馈加锁；两进程 HTTP 12/12）
  session-archive-1/ 会话归档/恢复/永久删除实现批：旧代码、哈希、30 项单元测试、jsdom UI 49/49 走查
  windows-selfcheck-1/ Windows 自检脚本报告与 Linux 沙箱 26/26 输出副本（Windows 实机未验证）
  pilot-package-1/ 试点包：可重复打包/干净目录验证脚本、清单与报告（第五轮重建，40/40；历史-第三轮/、历史-第四轮/ 保留旧包）
  pilot-1/         3–5 人小范围预走查材料 + summarize_pilot.py 汇总工具与虚拟示例（非 T7；尚未开始，等待参与者）
  favorites.json   本机收藏（运行时数据）
  feedback.jsonl   结果卡反馈（运行时数据）
  preview/         静态界面预览与端到端截图
```

## 会话与留痕

每个会话在 `runs/m3/sessions/<session_id>/` 下保存 `session.json`；每轮在 `turn-<n>-<时间>-<随机>/` 下保存：

`input.json`、`facts.txt`、`facts-raw.txt`、`retrieval.json`、`card.txt`、`card-raw.txt`、`validation.json`、`final.json`、`批次说明.json`、`run.json`。

模型原答、提示 SHA256、候选顺序、耗时和错误都保留，便于复核。旧会话不会被覆盖；界面“新会话”只清空当前页面，不删除磁盘记录。

## HTTP 端点

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 界面 |
| GET | `/api/health` | 后端、模型、key 状态、提示 SHA、案例库统计、收藏/反馈数、示例 |
| GET | `/api/quality` | 质量基线 |
| GET | `/api/examples` | 示例题面 |
| GET | `/api/library?q=&kind=&year=&specialty=&limit=&offset=` | 案例库检索/筛选 |
| GET | `/api/library/stats` | 案例库统计 |
| GET | `/api/favorites` | 收藏列表 |
| POST | `/api/favorites` | `{"file","section","title"}`；再次提交同一键为取消收藏 |
| GET | `/api/sessions?limit=&archived=1` | 历史会话列表；`archived=1` 列已归档会话 |
| GET | `/api/session/<id>` | 会话详情与最新一轮结果（已归档会话返回 404） |
| POST | `/api/session/<id>/rename` | `{"name":"..."}` |
| POST | `/api/session/<id>/archive` | 归档到 `runs/m3/sessions-archive/`；分析中/已归档返回 409 |
| POST | `/api/session/<id>/restore` | 从归档移回 `runs/m3/sessions/` |
| POST | `/api/session/<id>/delete` | 仅已归档会话；`{"confirm":"永久删除"}` 二次确认，否则 400 |
| POST | `/api/analyze` | `{"session_id":"...","turns":["..."],"name":"..."}`；首轮不传 `session_id` |
| POST | `/api/new` | `{"name":"..."}` 新建空会话 |
| POST | `/api/extract?name=file.docx` | 原始文件字节；返回抽取文本 |
| GET | `/api/export?session_id=...&turn=...&format=md\|docx` | 下载结果卡 |
| POST | `/api/feedback` | `{"session_id","turn","rating":"useful\|fix","note"}` |
| GET | `/api/source?file=...&section=...&quote=...` | 只读原文；路径越界会被拒绝 |

`/api/analyze` 的响应含 `card`、`candidates`、`validation`、`previous`、`history`、`run_dir`、`backend`、`model`、`elapsed_ms`。模型或校验失败时返回 `ok:false`，保留 `error`、`validation`、`card_raw` 和运行目录。

## 测试

```powershell
python -B -m unittest m3.test_m3 -v
```

测试覆盖：DeepSeek 客户端请求与解析（本机 mock，不访问外网）、401 鉴权错误、`.env` 读取与不覆盖已有环境变量、实时出卡补充规则只进入 `card` 阶段、可选引文保护层、`counter` 形状修复、回放题面映射、Q02→Q07 首案切换与原文定位、原文路径越界、会话前缀保护、案例库检索/筛选/非法分页、收藏切换、txt/docx 抽取、Markdown/DOCX 导出（ui-fix-2 起检查 `keepNext` 与“成立条件”仅标签加粗）、反馈追加、会话重命名与详情；ui-fix-1 新增 7 项：索引记录的旧机正文路径不可访问/不存在时回退项目内目录、错误提示文案补充、端口绑定失败不抛栈、后端未配置时返回带提示的 502、更新失败保留上一轮结果与轮次、损坏会话的明确报错；ui-fix-2 新增 3 项：端口连接探测、`bind_server` 跳过被占用端口、`main()` 换端口时打印实际地址并返回 0；第四轮新增 3 项：归档后现役不可见且可恢复、永久删除仅限已归档且需二次确认、非法 id 与正在分析的会话被拒绝（409）。第五轮新增 3 项：文件锁互斥/释放、两实例并发收藏增删无丢失更新、两实例并发归档/恢复/删除/跨进程 busy/反馈追加无坏行。共 **33 项**。这些测试也在**无 `.env`、无 key 的试点包解压目录**中运行（33/33 OK）；第五轮试点包干净目录验证 **40/40** 通过（含归档/恢复/永久删除、组织者工具 2 项、jsdom UI 49/49、包内 Windows 自检脚本 26/26），见 [pilot-package-1 报告](../runs/m3/pilot-package-1/报告.md)。

真实用户路径走查（jsdom + 真实 HTTP 服务，含实时、401、重启持久化、模拟换机）见 [runs/m3/delivery-walk-1/走查报告.md](../runs/m3/delivery-walk-1/走查报告.md)；第一轮修复见 [runs/m3/ui-fix-1/report.md](../runs/m3/ui-fix-1/report.md)；第二轮端口/导出修复与收口见 [runs/m3/ui-fix-2/report.md](../runs/m3/ui-fix-2/report.md)、[runs/m3/delivery-walk-2/走查报告.md](../runs/m3/delivery-walk-2/走查报告.md)；正式 T5 准备包见 [runs/m3/blind-set-2/README.md](../runs/m3/blind-set-2/README.md)。

实时单题冒烟：

```powershell
python -B -m m3.smoke --item Q02 --out runs/m3/live-smoke-3
python -B -m m3.smoke --item Q06 --out runs/m3/live-smoke-3
python -B -m m3.smoke --item Q07 --out runs/m3/live-smoke-3
```

实时十二份批次（会消耗 API 额度，不覆盖已有目录）：

```powershell
python -B -m m3.live_batch --out runs/m3/live-batch-6
python -B -m 验收.metrics runs/m3/live-batch-6 --gate --rubric runs/m3/live-batch-6/评分.json
```

静态预览：

```powershell
python -B -m m3.make_preview
# 打开 runs/m3/preview/ui-preview.html
```

## 已知边界

- 单用户、本机使用；没有登录、权限和多用户隔离。不要把 `--host 0.0.0.0` 直接暴露到公网。
- 会话管理已支持重命名、归档、恢复到 `runs/m3/sessions/`；**永久删除只对已归档会话开放**且需界面二次确认 + 服务端 `confirm="永久删除"`，默认操作是归档而非删除（实现与走查见 [session-archive-1](../runs/m3/session-archive-1/report.md)）。
- 回放模式只覆盖验收题库，不是通用离线模型。
- 导出 DOCX 是最小 OOXML 包；已用 LibreOffice 渲染核对（见 [word-render](../runs/m3/delivery-walk-2/word-render/README.md)），但**未在 Microsoft Word 实测**；打印/存 PDF 未在真实浏览器验证（Windows 实机检查清单第 4–5 项）。
- 案例库专业标签按标题/小标题粗分，只用于浏览，不作为质量判定。
- 实时质量是开发人非盲评的单批结果；生产化还需要第二名评分人、新的真实脱敏盲测集、密钥管理、部署与备份方案。`ui-fix-1`/`ui-fix-2` 均未改提示与检索（`prompts/结果卡.txt`、`m2/flow.py`、`m3/backends.py`、索引、scopes 哈希不变），`live-batch-10`/`run-live-3` 质量结论继续适用。
- 走查工具（jsdom）只验证 DOM 与真实 HTTP 交互，不渲染 CSS 版式；Windows 实机自动自检 2026-12-20 **26/26 通过**（`runs/m3/windows-selfcheck-1/实机-20261220/`：`.bat` 双击/选解释器、服务启停与端口换端口/回原端口、回放与导出结构、归档/恢复、Edge/Chrome 检测）；**仍未在 Windows 实机验证** Microsoft Word 真实版式与 Chrome/Edge 打印/存 PDF（见 `runs/m3/delivery-walk-2/Windows实机检查清单.md` 与 `自检结果/待回传清单.md`）。
- 端口占用时自动改用后续端口（最多 10 个）并打开实际地址；两个实例可同时运行并共享同一数据目录：收藏在 `store.lock` 内重读最新列表后原子写、反馈追加与归档/恢复/删除及 `index.jsonl` 审计在 `store.lock` 内串行、正在分析的会话由跨进程 `sessions/<id>.lock` 保护（另一实例归档/再分析得到 409）。**Linux `fcntl` 已实测（33 项单元测试 + 两进程 HTTP 12/12）；Windows 实机自检 26/26 已跑通单进程下的 `msvcrt` 锁路径（收藏/反馈/归档/恢复/分析持锁无异常），两窗口共享数据目录的跨进程竞争仍待 `Windows实机检查清单.md` 3b 验证。**
- 正式 T5 盲测准备包 `runs/m3/blind-set-2/` 尚无题目；等待新真实脱敏素材与两名资深评分人，不得用 blind-set-1 或旧题代替。其裁决表模板已在 `blind-set-2-fix-1` 增加 `@media print` 并用无头 Chromium 160 验证（4 页 A4、42 行、表头重复、无控件、无背景可读）；标注表模板已在 `blind-set-2-fix-2` 修复（`@media print` 打印全部题目、题数/标题/进度/toast 动态生成；20 条虚拟题屏幕 22/22 + PDF 14/14，空白 10 页/填满 11 页 A4，无控件/占位符，每页表头；见 `../runs/m3/blind-set-2-fix-2/report.md`）。正式 blind-set-2 仍**未建集**。
- 试点包：`dist/广东造价争议案例助手-试点包-20261218.zip` 由 `runs/m3/pilot-package-1/build_pilot_package.py` 构建（白名单 + 扫描），由 `verify_pilot_package.py` 在干净目录验证（第五轮 **40/40**；zip 20,019,946 字节，sha256 `3f63e73b…`，1,170 文件）；包含组织者工具（`runs/m3/pilot-1/` 汇总脚本/模板/虚拟示例；`runs/m3/blind-set-2/` 标注表模板与生成源 3 文件）。构建脚本只改包内副本索引的 meta 路径，原索引不变。第三/四轮产物在 `pilot-package-1/历史-第三轮/`、`历史-第四轮/`。
- 3–5 人预走查材料在 `runs/m3/pilot-1/`；**不是 T7**（T7 要求 10–20 名工经人员），尚未开始，等待见其 `等待项.md`。回收汇总工具 `summarize_pilot.py`（标准库）读反馈/观察/问题 CSV 输出 Markdown/JSON，虚拟示例 3 人/5 问题（`示例/`，非真实数据）；真实 `回收/` 为空。
- Windows 实机一键自检：`Windows自检.bat` + `scripts/windows_selfcheck.py`（26 项自动检查，隔离数据目录，写 `自检结果/` 与 `待回传清单.md`）；Linux 沙箱自测 26/26，**Windows 实机 2026-12-20 回传 26/26 PASS**（Windows 11、Python 3.12.10、Edge 159/Chrome 159；证据 `../runs/m3/windows-selfcheck-1/实机-20261220/`）。Word 版式与 Chrome/Edge 打印/存 PDF 两项人工项仍待回传。
