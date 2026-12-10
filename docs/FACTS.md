# FACTS — 硬结论表

用法：**grep 条目号或关键词，别通读。** 每条都带适用范围；范围之外的，按“没测”处理。

图例（每个数都带其中一个）：

- **[MM]** = MiniMax-M3.1-Flash（经 magpie 本地网关；日志里的路由名第 2–5 课是 `minimax-code-global/MiniMax-M3.1-Flash`，第 6–8 课是 `minimax-code/MiniMax-M3.1-Flash`——同一个模型名、同一个网关，当时没有发现行为差别，但**没有专门对比过两条路由**；以 `collect-state.py` 打出的 models.json 为准）+ pi **1.5.0** + 用户的 WSL（node 24.15.0）。**当前基线。**
- **[DS]** = DeepSeek V4.1 Flash（`workbuddy-ai/deepseek-v4.1-flash`）+ pi **1.3.0**，10 月的评测；那个模型的免费期结束，11-03 已换掉。换模型就要重算价格。
- **[mock]** = 沙箱里的模拟网关。只证明机制（前缀、事件、安装），**不是**真实网关的证据。
- **[src]** = 读 pi 源码或文档得来，没有被数据验证。
- 出处：`L2` = 第 2 课（11-05），`L3` 11-07，`L4` 11-09，`L5` 11-13，`L6` 11-17，`L7` 11-19，`L8` 11-21；`S11-22`、`S11-23` = 交接时在沙箱里复测。
- 10 月的 [DS, pi 1.3.0] 评测批次**按日期区分，别混**：`suite1` = 10-23 的第一次套件（pi 默认档）；`think-low` = 10-24（thinking 降到 low，隔天单独跑）；**`R2` = round 2 = 10-25**（think-low 的同配置重跑 + v1 配置包，各 24 次）；`R3` = round 3（10-29 前，难题与消融）；`R4` = round 4（10-31）。证据日志在 `archive/evidence/lessonN/`，旧手册/路线图导出在 `archive/docs-2026-11-21/`（`rg 关键词 archive/`）。
- n = 每格重复次数。价格单位：美元 / 百万 token。

---

## A. 账单怎么算

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| A1 | 价格 | 输入 0.15 · 缓存读 0.015 · 输出 0.60 · cacheWrite 不单独计价（0） | [MM] `models.json`；[DS] 缓存读是 0.003（1/50） |
| A2 | 缓存读 = 输入价的 1/10；输出 = 输入价的 4 倍 = 缓存读的 40 倍 | — | [MM] 算术 |
| A3 | 一个前缀命中与否差 10 倍 | 3.6k token：命中 $0.000054 / 未命中 $0.00054；6k：$0.00009 / $0.0009；10 万：$0.0015 / $0.015 | [MM] 算术 · L2 |
| A4 | 一个请求的钱 = T×0.015/M + U×0.135/M + O×0.60/M（T 总输入，U 没命中的输入，O 输出） | 第 8 课里 6 句追问的实测残差 < $0.00004 | [MM] · L8 |
| A5 | 成本构成（suite1 的 pi 运行，默认档） | 输出 81%、未命中输入 17%、缓存读 2% | [DS, pi 1.3.0] · suite1（10-23，在 round 2 之前） |
| A6 | 真实会话稳态缓存命中 | 93–97% | 经 magpie，pi · 10–11 月体检 |

## B. 缓存行为（在他的网关上）

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| B1 | 缓存只认**完全相同的前缀**。追加安全：追加一轮命中 99.45%，原样重发 99.97% | pi 路径 4096/4097 | [MM] L2 |
| B2 | 改系统提示的末尾/中间/开头，**前面一字没动的那一大段也几乎全不命中** | 0–5%（pi 前缀约 4k token；api 约 1.8k） | [MM] L2，每格 n=1 |
| B3 | 每轮改系统提示末尾（K1）、在第一条用户消息最前面加东西（K4）：每次都整段重付；追加一条消息（K2）：不丢 | K1 10/10、K4 10/10、K2 1/10、背景 K0 3/10；K1 是 K0 的 6.7 倍花费（中位数） | [MM] L5，n=5×2 句 |
| B4 | 改“最后一条用户消息的末尾”（K3）：**读不出来，别用** | 5/10，对背景 p=0.12，对 K1+K4 p=0.002 | [MM] L5 |
| B5 | 会话中途换 thinking 档位 / 工具表 / 说明，各断一次缓存 | thinking 8/8、tools 5/5、instructions 5/5、全改 5/5；没命中量中位数 4,353–4,983（≈整段 4,450 的 98%）；背景 0/16 | [MM] L6，n=5–8 |
| B6 | 断一次就够，后面恢复；切回原样 4/6 命中、2/6 再断 | 第 3 句断崖 0/23；往返 2/6（p=0.065，待定） | [MM] L6 |
| B7 | 一次中途切换的钱 | 约 4.5–5.1k 历史：$0.0006–0.0007；4 万历史：$0.0054；50 句×1 万历史每句改一次系统提示：$0.0675 | [MM] L5/L6 算术+实测 |
| B8 | 会话 id、`x-session-affinity` 头不影响缓存；新会话同一前缀命中 97.8% | — | [MM] L2 |
| B9 | 寿命：pi 路径 15 分钟内回来是热的，30 分钟后是冷的；15–30 之间没测 | 各 1 个样本；api 路径不单调，别依赖 | [MM] L2 |
| B10 | 新会话的**第一个请求**冷热两档，没找到控制办法 | 热 10/23（没命中中位数 546.5，$0.000115）· 冷 13/23（1,951，$0.000310，2.7×） | [MM] L7 → 别拿首请求当成本基线 |
| B11 | **背景随机整段重付**：长请求（≈4.4k token）约 20%；短请求（≤2k）0/164 | K0+K2 4/20；L4 0/164 | [MM] L5/L4；5 次的中位数也可能被背景打翻 → 比较要 ≥5 次 + 对照臂 |
| B12 | 小异常，**别追**（每次 <$0.00004）：约 6% 请求多 66/67 输入 token（K0 无扩展也有，来源不明）；缓存读偶尔非 128/256 倍数（128/186/188 反复出现）；文档的 512 token 门槛对不上（几百 token 也读到缓存） | 7/111；L3 的 209–267 token 请求缓存读非 0 | [MM] L2/L3/L5 |
| B13 | 按块存储“只改最后一个词只丢最后一块”被推翻（0%，而 11-04 探针里 93%，原因没解释） | — | [MM] L2 |

## C. 每样东西占多少前缀（每请求，实测差值）[MM]

| # | 东西 | token | 出处 |
|---|---|---|---|
| C1 | v1 的 AGENTS.md（8 条） | **+285**（L2 测得净增 281）≈ $0.0000043/请求 | L4 A1, L2 |
| C2 | 再加一条一行规则 | +41 | L4 |
| C3 | 第 1 个可见技能 / 之后每个 | +132 / +59 | L4 |
| C4 | 隐藏技能（`disable-model-invocation`）、闲置的提示模板 | +0；用时：模板 +40，`/skill:名` +97 | L4 |
| C5 | 内置工具：只开 read / 再开 bash+edit+write | +368 / 合计 **+1,013**（≈3.5 个 AGENTS.md，$0.0000152/请求） | L4 A6（我押 160–260，错了） |
| C6 | 只观察/拦截/通知的扩展（含 v1 的三个） | **0** | L5 S1/S2 |
| C7 | 扩展注册一个工具 | **+42**；再加 promptSnippet/promptGuidelines +94.5（去掉 67 的异常约 +61） | L5 S3/S4 |
| C8 | 扩展给系统提示加 sections / 强制 systemPrompt 加一句 / 追加一条用户消息 / context 钩子在最后一条用户消息尾加一块 | +14 / +6 / +13 / +7 | L5 S5–S8 |
| C9 | MCP：hidden / codemode / deferred / direct（3 个工具）/ direct（12）/ direct（30） | +0 / **+556** / **+292** / +277 / +1,174 / +3,007 | L6，12 与 30 个工具的服务器；codemode、deferred 与工具数无关 |
| C10 | direct 每个工具 ≈101 token；盈亏点 556÷101 = **5.5 个工具** | 20 个工具的服务器：codemode +557、direct +1,961（每个 98）、n*=5.7；deferred +226（比 +292 少 66，没查） | L6 |
| C11 | 换算：字符→token 约 4.6 字符/token；工具定义 JSON 偏贵（约 0.26 token/字符），写进消息/系统提示的文字偏便宜（0.15–0.24） | — | L5 |
| C12 | **真网关上 pinew 的第一个请求**（v1.3.0 的默认：四个工具 + AGENTS.md 8 条 + 提示“Reply with the single word OK.”，thinking low） | 1,902 token（input 1,902 + 缓存读 0 + 写入 0），output 3，花费 $0.0002871（= 1,902×$0.15/M + 3×$0.6/M，和 models.json 价格表吻合）。同一请求在 mock 上数出 1,642（估算 1,601），真网关的 token 数约是 mock 计数的 1.16 倍（只此一例） | [MM] 真网关，pi 1.5.0，n=1，11-26，`tools/smoke.py record before` |
| C13 | **装完前缀不变，在真网关上确认**：同一个烟测请求，装之前（复制式 v1）1,902 token，装之后（包）1,901 token，差 −1（容差 ±70）；装后第一个请求 input 109 + 缓存读 1,792，花费 $0.000045 = 109×$0.15/M + 1,792×$0.015/M + 3×$0.6/M，和价格表吻合 | [MM] 真网关，pi 1.5.0，n=1 对 1，11-26，`tools/smoke.py compare before after` |

## D. 思考档位 [MM]

| # | 结论 | 数 | 出处 |
|---|---|---|---|
| D1 | 档位对输出 token 的影响**没测出**（≠没有）。low÷max（两道谜题的几何平均）：pi-budget 0.82 · pi-adaptive 0.70 · api 0.88，都在事先定的“没有效果”区间 0.67–1.5 | 事后合并：0.80（0.67–0.95）/ 0.75（0.54–1.03）/ 0.86（0.64–1.14）。这个实验只看得出“减半”以上；真有的话是 ~0.75 的小效果，分不出 0.75 和 1 | L3，n=3/格，108 次请求，$0.0167 |
| D2 | 题太容易：谜题思考只有 49–135（count）/ 423–775（subsets）token，**低于 pi 最小预算 2048（low）**，所以也回答不了“网关认不认 budget_tokens” | max 档 18/18 答对 | L3 |
| D3 | `--thinking off` 关不掉思考：这个模型一定会想，off 被抬成 low | — | L3 |
| D4 | v1 默认 `defaultThinkingLevel: low` 保留；不加 `compat.forceAdaptiveThinking` | — | L3 |
| D5 | 档位值多少钱：一次请求的思考只值 $0.00003–0.0005；**真正花钱的是长尾**（偶尔想几万 token） | [DS, pi 1.3.0] 一次失控 13.4 万输出 token（$0.088，约 17× 该题中位数）→ 预算护栏（随 v1 在 round 2 起测） | L3；失控发生在 suite1（10-23） |
| D6 | **别拿这个当 MiniMax 的数**：[DS, pi 1.3.0] thinking low 比默认（线上发 high）便宜约 40%（按题取中位数，成本 ×0.61，区间 0.41–0.74），24/24 通过 | — | think-low（10-24，round 2 之前单独跑；对照是 suite1 的默认档） |
| D7 | 没验证：MiniMax 文档说思考深度由 `output_config.effort` 控制（默认 max），pi 在这条路上发的是 `budget_tokens`（low=2048；没设档位时 8192）→ 可能被网关忽略 | — | L3 [src]，S11-22 看到请求体 |
| D8 | 中途换档位断缓存，见 B5 | — | L6 |

## E. 规则、技能、模板怎么送到模型 [MM] L4

| # | 结论 | 数 |
|---|---|---|
| E1 | 一条一行的规则：写进 AGENTS.md / 写成提示模板 / `/skill:名` 点名，三种送法第 1 句都 **15/15** 照做，隔一句无关话后第 3 句也 15/15；对照（什么都不放）0/8 | 只测了 1 条规则、1 个模型 |
| E2 | 描述写清楚的可见技能：模型 15/15 自己去读；描述含糊的只有 **8/15**，另 7/15 **静默**没用上 | skill-good 与 skill-vague 同时换了名字和描述，分不开 |
| E3 | 必须照做的规则别只放可见技能；放 AGENTS.md（改它的代价是整段重付，所以写短并在开会话前改），或手动 `/skill:名` | — |
| E4 | 没测：多条/冲突/很长的规则；长对话后规则被冲淡；其他模型 | — |

## F. 扩展（pi 1.5.0）

| # | 结论 | 出处 |
|---|---|---|
| F1 | 扩展 API：`pi.registerTool(defineTool(…))`、`pi.on("before_agent_start" \| "tool_call" \| "message_end" \| "agent_settled" …)`、`ctx.compact()`；`tool_call` 可返回 block；`-e 文件.ts` 一次性加载，`-ne` 不加载任何扩展 | L5 [src]+实测 |
| F2 | `before_agent_start` 在 triggerTurn 时也会触发（1.2.0 起）；语义变过的事件一律当高危，写“契约测试”（`--mode json` 装载并断言） | 路线图升级纪律 |
| F3 | `--tools` 白名单管**所有**工具（内置、扩展、MCP） | L5/L6 |
| F4 | 工具结果顶层的 `usage` 计入 pi 的合计（页脚、/session、RPC）但**不发给模型** | L8 |
| F5 | 1.5.0 的唯一破坏性变更：工具参数校验改用 pi-schema（TypeBox 里超出 JSON Schema 的写法不再生效，校验失败时模型看到的提示格式变了）；系统提示收紧 447 字符；User-Agent 变成 `pi/1.5.0 (…)` | 11-03 升级演练 |
| F6 | 安全带在 print/json/rpc 模式没人能点，直接拒绝：沙箱里 `rm -rf old` 被拦、目录保留；`--no-extensions` 则被删 | S11-22 [mock] |
| F7 | `before_agent_start` 里每轮追加消息是安全的（K2），改系统提示不安全（K1） | B3 |
| F8 | **`agent_before_settle`**（pi 文档里“最后一个可操作的边界”，另有可操作的 `turn_end`；`agent_settled` 只通知、不能续跑）：处理器返回 `{ entries: [...event.entries, {type:"custom_message", customType, content, display:false}], continue: true }` 就追加条目并保证再发一次请求；文档示例用一个布尔旗标防重复；用户中止（Esc）时条目照提交、续跑被抑制。**v1.4 验证闭环的钩子线索**（旧路线图的候选表里就写着它） | [src] pi 1.5.0 `docs/extensions.md` 与 CHANGELOG；**没跑过**，用前先写 mock 契约测试 |
| F9 | models.json 的 `compat`：provider 级与模型级会合并，**模型值逐字段覆盖 provider 值，适用哪些字段取决于模型的 `api`**（pi 文档 `docs/models-configuration.md` “Compatibility”）。用户的真配置：provider 级 `api: openai-completions` + `compat.sendSessionAffinityHeaders: true`，模型条目 `api: anthropic-messages` → `x-session-affinity` 照常发出（L2）。S11-23 复测（嗅探服务器看请求头，请求路径 `/v1/messages?beta=true`）：provider=anthropic：无 compat 无头、provider 级 compat 有头、模型级 compat 有头；provider=openai-completions + 模型=anthropic：无 compat 无头、provider 级 compat 有头、模型级 compat 有头。不起作用的是属于**另一种 `api`** 的字段 | L2、S11-23 [mock，pi 1.5.0] |
| F10 | `pi install git:github.com/gnk48lb/pinew` 三种写法都装得上：`@<完整提交号>`（输出 `HEAD is now at 5a343e4`）、`@main`、不带 ref；`pi list` 列出；克隆在 `$PI_CODING_AGENT_DIR/git/github.com/gnk48lb/pinew`。pi 的文档（`docs/packages.md`）：git 的 tag 和提交号是 pinned，包更新不会移动已配置的 ref，分支则跟着走。`@v1.x.y` 没法测（远端没有 tag，见 F11）；带斜杠的分支名没测 | S11-24 [沙箱，pi 1.5.0，隔离的 HOME 和 agent 目录，n=3（各 1 次）] |
| F11 | **云端会话（Claude Code on the web）的 GitHub 代理**：拒绝删分支和推**非分支**（tag），不限制能更新哪个分支（所以可直接推 `main`）；GraphQL 一律 403（`gh pr`/`gh issue` 不可用，REST 的 `gh api repos/{owner}/{repo}/…` 可以）；只服务挂到会话上的仓库 | 文档 `code.claude.com/docs/en/cloud-environments.md` “GitHub proxy”（11-24 读）；实测：推 `main` 成功，推带注解的 `v1.0.0` → `POST git-receive-pack` 403，n=4 [git 2.43.0，沙箱，`gnk48lb/pinew`] |
| F12 | **用户的新账号是免费版（11-24）**：没有云端会话（官方文档：云端会话属 Pro/Max/Team，奖励额度只给 Pro/Max；Engadget 2026-06-03：免费版不能用 Claude Code），普通聊天的新会话回复“没有 add_repo 工具”，推不了 GitHub。沙箱对 github.com 在 Cowork 的虚拟机里是“只能下载”（`git clone/fetch/pull` 可以；`git push`、SSH、LFS 被拦）；普通聊天的沙箱没核实。额度：约每 5 小时十几到几十条消息（Engadget 转述，没核实） | `claude.com/docs/cowork/guide/network-access`、`support.claude.com/en/articles/17152539`、Engadget 2026-06-03；用户 11-24 贴的新会话首条回复 |
| F13 | `pi install <本地路径>` 往 `settings.json` 的 `packages` 里写**相对 agent 目录的路径**（例 `../../../home/claude/pinew`）；重复装只留一条；`pi remove` 后留下 `"packages": []`；`pi list` 打印条目和解析后的绝对路径。`pinew.py` 直接写同一个字段（`os.path.relpath(repo, agent)`），`check.py` 比对它和 pi 自己写的一致 | S11-26 [沙箱，pi 1.5.0，隔离 agent 目录，n=1 每种] |
| F14 | 扩展里 `fileURLToPath(import.meta.url)` 在 pi 1.5.0 的加载器下可用：`preset.ts` 读到包内的 `config/presets.json`，agent 目录里**没有** `presets.json` 时 `--preset explore`（只读四件套 + READ-ONLY）和 `--preset deep`（high、DEEP MODE）都生效 | S11-26 [mock，pi 1.5.0，n=1 每个，`tools/check.py`] |
| F15 | 全新安装 pinew 后，发给模型的 system + tools 的 sha256 与“复制式 v1”**完全相同**（system 3,375 字符 + tools 2,952 字符 ≈ 1,601 token，按 4 字符/token 估）：包搬家的前缀代价是 +0。真网关上的对应检查是 `tools/smoke.py compare before after`（用户跑） | S11-26 [mock，pi 1.5.0，n=1，`tools/golden/request.json`] |
| F16 | pi 首次运行会在 agent 目录里自己建 `auth.json`（`{}`，权限 600）和 `models-store.json`；比较“安装前后目录是否逐字节相同”时要把安装前的快照放在 pi 第一次跑过之后，或排除这两个文件（`check.py` 两样都做了） | S11-26 [沙箱，pi 1.5.0] |
| F17 | `before_agent_start` 每条用户消息触发一次（RPC 的 `prompt` 也触发），扩展可以 await 它做事（`undo.ts` 在这里拍检查点）；`pi.exec` **没有 env 选项**，所以要设 `GIT_INDEX_FILE` 就得用 `node:child_process` 的 `execFile` | S11-26 [pi 1.5.0 类型定义 + docs + RPC 实测] |
| F18 | `/undo` 机制（临时 git index → `write-tree` → `commit-tree` → `refs/pinew/cp/…`；还原用 `diff-tree` + `checkout-index`）：6 万行级的“造出来的大仓库”（30,000 个已跟踪 + 100 个未跟踪文件）上，手工量一次快照 0.06 s，带检查点的一条消息总共 1.93 s（含 pi 启动），整个 `/undo` 0.72 s。**只在本地磁盘上量过；仓库在 `/mnt/c`（9p）上会慢得多，5 秒超时会降级并提示** | S11-26 [沙箱，git 2.43，pi 1.5.0 + mock，n=1] |
| F19 | RPC 里扩展 UI 事件：`notify` → `{"type":"extension_ui_request","method":"notify","message":…}`，`setStatus` → `statusKey`/`statusText`；斜杠命令的这些事件在它的 `response` **之前**到；mock 的多消息脚本按“会话里已有的工具调用个数”选第几步，所以第 k 条消息要在前面放 k−1 个占位步骤 | S11-26 [pi 1.5.0 RPC + mock，`tools/check.py` 的 `Rpc` 类] |
| F20 | 每轮花费行用 `message_end` 里 assistant 消息的 `usage`（`input/output/cacheRead/cacheWrite/cost.total`）；3 个请求的会话里逐轮累加 = `get_session_stats`（tokens 与 cost 到 1e-6）。真网关上的对应检查：真机上跑一段对话后 `/cost` 对 `/session` | S11-26 [mock，pi 1.5.0，n=1，`tools/check.py`] |
| F21 | **官方 plan-mode 的行为**（读过 `index.ts`+`utils.ts` 全文）：`--plan` 是它自己注册的标志；开局把工具表换成 read/bash/grep/find/ls（**去掉 edit/write**）；每条用户消息之后**追加**一条 `[PLAN MODE ACTIVE]` 自定义消息（约 110 token，`display:false`），系统提示一个字不动——同一工具集不开计划模式时的系统提示与它逐字相同；`/plan` 关掉时 `context` 事件把旧的计划消息从对话里滤掉（一次断缓存，和换工具表那次是同一次）。官方文本提到 `questionnaire` 工具和 brave-search 技能，本包里都没有，已删 | [RPC + mock，pi 1.5.0，n=1，`tools/check.py` plan 组] |
| F22 | **官方 plan-mode 的只读白名单有漏洞**：`find . -delete`、`curl -o file URL`、`sed -i` 不在它的“破坏性”列表里，白名单又放行了 `find`/`curl`/`sed -n`，所以能过；pinew 的副本补了三条，`check.py` 用真实的 `find -delete`（文件还在）和 `curl -o`（没写出文件）验证被拦 | [读源码 + 沙箱实测，pi 1.5.0] |
| F23 | **`agent_before_settle` 的实际行为**（pi 1.5.0，`verify.ts` 实测）：处理函数返回 `{entries: [...event.entries, 一条 custom_message], continue: true}` 后 pi **再发一个请求**，那条消息作为 user 角色文本块追加在对话末尾（前缀只追加，系统提示和工具表不变）；一条用户消息里会有**多个 `agent_end`**，最后只有一个 `agent_settled`（所以等一条消息跑完要等 `agent_settled`，不是第一个 `agent_end`）；中断（Esc）的运行不会调用这个钩子（文档，未在真机上按 Esc 实测）；mock 里用 `when_last_user_contains` 脚本化“先失败、收到验证消息后修好” | [RPC + mock，pi 1.5.0，n=1，`tools/check.py` verify 组] |
| F24 | **升级演练：pi 1.6.1（pinned 1.5.0）**：pinew 的 114 项检查在 mock 上**全绿**，黄金指纹**没变**（pi 自己的系统提示和这 4 个工具的描述这一段没动）。pi 日志里和 pinew 相关的行为变化：①1.6.1 把 `showCacheMissNotices` 拆成 `notices.cacheMisses/cacheWarming/compactionCosts/reasoningDrops`，旧值在内存里迁移、**启动时不改写 settings.json**（实测）；②1.5.1 起 `cacheWarming` 默认从 `streaming` 改成 `idle`：两次运行之间最多 30 分钟内会在“预计划算”时发保温请求（有 `notices.cacheWarming` 提示）；③1.6.0 起 `find` 工具的路径模式相对搜索目录。**这只说明 mock 上能升；真网关数字要升完用 `smoke.py`/`measure-tiers.py` 重量** | [mock，pi 1.6.1，n=1，`tools/upgrade-drill.py`，11-27] |
| F25 | **`delegate.ts` 的机制与代价**（pi 1.5.0，mock）：pi 的系统提示**不列**没有 `promptSnippet` 的扩展工具，所以这个工具的前缀代价全在 `tools` 的 JSON 里（759 → 精简描述后约 500 字符，**开着时每请求 +125 token（mock 估算）**，关着 +0）；助手进程用 `--mode json -p --no-session --no-extensions -ns -np -nc --tools read,grep,find,ls` 在 1.5.0 上都被接受，助手系统提示里没有 AGENTS.md；工具结果顶层 `usage` 被 `get_session_stats` 计入（总 token 比主会话自己的 message_end 之和多出助手的两个请求）；超时用 SIGTERM 杀进程后主模型收到“timed out”文字；**lesson 8 的真网关验收（追问成本 ≤0.25×、回本 ≤7 句、回传 ≤ 上限 10/10）没做** | [mock，pi 1.5.0，n=1，`tools/check.py` delegate 组] |
| F26 | **pinew 在评测台里的干跑**（评测台自带的“脚本化解题”mock + 真 pi 1.5.0，**含它的 Landlock 沙箱**）：候选配置 = `settings.json`（`packages:[仓库路径]` + 自有键）+ `AGENTS.md`，p01/p02 与空白基线一样解出（`tests_failed 0`、无 agent/infra 错误、没偷看）；首请求比空白基线大 383 token（mock 计数，主要是 9 条 AGENTS.md 规则），5 轮总 prompt 9,693 对 7,776。评测台的 `setup` 要求 Claude Code 在 PATH（他的在 `~/.nvm/.../claude 2.1.128`）；`suite --agents pi` 不需要先跑 `smoke`；`report --label A --label B --label C` 自带噪声表和 W/T/L；打包的 `.txt` 不含密钥（README 写明，`configs/` 不打包） | [mock，pi 1.5.0，n=2，11-27] |

## G. 预设与 MCP（L6，n=5–8）[MM]

| # | 结论 |
|---|---|
| G1 | 预设字段：provider / model / thinkingLevel / tools / instructions。**省略 model、thinkingLevel、tools = 保持上一个预设设的值**，只有 `instructions` 不沿用（我 11-14 写反过，11-15 测出）。v1 的两个预设都没写 model → 不换模型 |
| G2 | 读取位置：`<agentDir>/presets.json`，再 `<cwd>/.pi/presets.json`（项目覆盖全局）。**缺文件时 `--preset X` 静默无效**（工具照旧、无指令、无报错）[S11-22 实测，pi 1.5.0] |
| G3 | 预设 `tools` 白名单会关掉 MCP 入口（`codemode`/`tool_search`/direct 的工具名）并让系统提示里的 `mcp_servers` 段消失；开局 `--preset` 时 MCP 工具还在（原因没查）。办法：白名单里点名入口；开局选预设；或让 `preset.ts` 支持 `+名字/-名字` |
| G4 | 中途 `/preset` = B5 的断缓存，且可能同时关 MCP |
| G5 | MCP 实际使用（12 工具的服务器，1 道题，n=5）：direct 3 个请求 $0.000201（0.000196–0.000473）；deferred 4 个请求 $0.000402（2×）；codemode 5（4–9）个请求 $0.000804（4×）；三种都 5/5 答对。deferred 每次调 1 次 tool_search，加载后那个请求多付约 1.1–1.4k token（3/5），另 2/5 只多约 290（没查）。codemode 5 次都没读 codemode.md |
| G6 | 工具多、任务少时固定税大；工具少、任务常做时用起来的钱大。结论只限那台 12 工具的服务器和一道题 |
| G7 | **`--preset X` 会盖掉命令行的 `--thinking`**（`preset.ts` 文件头第 38 行写 “CLI flags always override preset values”，对 thinking 不成立）：`--preset` 在 `session_start` 里应用，比 pi 应用 `--thinking`（`main.js` 里的会话创建参数）晚。请求体里的 `budget_tokens`：`--preset deep --thinking low` → **16384**（high）；`--preset explore --thinking high` → **2048**（low）；无预设 `--thinking low` → 2048、`--thinking high` → 16384、只有 settings 默认 low → 2048；预设里没写 `thinkingLevel` 就不盖（`--preset t --thinking high` → 16384）。**`--tools` 是外层白名单**，预设的 tools 只能在里面取交集：`--preset deep --tools read` → 只剩 read；`--preset explore --tools read,bash` → 只剩 read；`--preset explore --no-tools` → 空。v1 的两个预设都写了 `thinkingLevel`，所以现在就会被咬到；v1.2 要修（ROADMAP v1.2） | 手册第 6 章（11-15 首测，只测了一次）、S11-23 复测 [mock，pi 1.5.0]；`dev/seed-check.sh` 里有一项检查它 |
| G8 | **v1.2.0 修了 G7**：`preset.ts` 在应用 `--preset` 之后，若命令行带 `--thinking X`/`--thinking=X`/`--model 名:档位`，把应用预设之前的档位放回去（扩展读不到 `--thinking`：`getFlag` 只管自己注册的标志，所以解析 `process.argv`）。六种组合：`--preset deep --thinking low`→2048、`--preset explore --thinking high`→16384、`--model magpie/MiniMax-M3.1-Flash:high --preset explore`→16384、`--preset deep`→16384、`--preset quick`→2048、`--preset review`（medium）→8192 | S11-26 [mock（请求体里的 `budget_tokens`），pi 1.5.0，n=1 每种，`tools/check.py`] |
| G9 | **v1.2.0 修了 G3/G4 的“关 MCP”部分**：预设应用 `tools` 时保留当前已启用的 MCP 入口（`mcp__*`、`codemode`、`tool_search`）。复现：3 个 direct 工具的迷你 MCP 服务器（`labs/lesson6/mcp/mini_mcp.js`），RPC 会话里先问一句，再 `/preset explore`：修前请求里的工具 = find,grep,ls,read（MCP 三个全没了），修后 = find,grep,ls,read + `mcp__mini__`×3；开局 `--preset explore` 本来就保留。**中途切换仍断一次缓存（B5）**，这里只是不再丢工具 | S11-26 [RPC + mock，pi 1.5.0，n=1，`tools/check.py`] |
| G10 | 四个档位相对“不带预设”的请求大小（system+tools，4 字符≈1 token 估算，**mock，不是真网关**）：quick +84、explore −57（少了 bash/edit/write 三个工具）、deep +65、review +179；`measure-tiers.py` 在 mock 上的首请求总数：无预设 1,312、+grep/find/ls 1,874（+562）、quick 1,395、explore 1,252、deep 1,377、review 1,483。**真网关数字待用户跑 `python3 tools/measure-tiers.py`**（旧估算 +0.61k 是 [DS, pi 1.3.0]，别当数） | S11-26 [mock，pi 1.5.0，n=1，估算] |
| G11 | **四个档位的真实前缀**（第一个请求的总 token 数，thinking low，**真网关**）：无预设 1,901；无预设 + grep/find/ls 2,472（**+571**）；quick 1,978（**+77**）；explore 1,896（−5）；deep 1,953（+52）；review 2,113（+212）。mock 估算的是 quick +84 / explore −57 / deep +65 / review +179、grep/find/ls +562：quick、deep、grep/find/ls 估得准，explore（少 3 个工具、多一段指令）和 review 偏差大——**以真网关为准**。每一档的第一个请求都是冷的（前缀变了）：$0.00027–0.00034，无预设那行 $0.00005（1,901 里 1,792 命中缓存）。钱上：搜索三件套 +571 token ≈ $0.0000086/请求（命中时）、$0.000086/次冷启动，可以忽略；是否带进 quick/deep 只取决于它让模型更少绕路没有，要 A/B（默认仍不带） | [MM] 真网关 minimax-code/MiniMax-M3.1-Flash，pi 1.5.0，n=1 每行，11-26，`tools/measure-tiers.py` |

## H. 长会话（L7）[MM]

| # | 结论 | 数 |
|---|---|---|
| H1 | 自动压缩触发点 = contextWindow − reserveTokens(16,384) = **1,032,192**（窗口 1,048,576；前提是 settings 里没写 `compaction` 一节，没验证）→ 日常基本碰不到 | [src]+算术 |
| H2 | 压缩的钱：摘要请求几乎吃不到缓存 | 摘要请求 $0.000412–0.000573（中位数 $0.000493）；压缩后第 1 个请求 8/8 把新历史按新输入价重付；一次压缩总共多花 $0.0006–0.0009（中位数约 $0.0008） |
| H3 | 回本点 | 小会话（4.5k→3k）约 35 个请求（23–38）；3 万 token 约 42–43；10 万约 12；103 万约 9（每个后续请求省 $0.000022 / 0.00011 / 0.0012 / 0.015） |
| H4 | `--continue` / `--fork` 立刻接着问：第 1 个请求“正常”，只多付 80–200 token 的没命中（`--continue` 5/5，`--fork` 5/5）；放 30 分钟以上按冷启动算（估） | |
| H5 | 会话文件只增不删（压缩也不删），分出去的那支不影响原来的 | |
| H6 | 没测：手动 `/compact`、`/tree`、`/fork` 的交互界面；摘要写得好不好（压缩后还记不记得要用的事实）——第 8 课测了一部分，见 I8 | |
| H7 | pi 自带示例里和压缩相关的：`custom-compaction.ts`（整段都摘要、可换更便宜的模型）、`trigger-compact.ts`、`handoff.ts`：只读了文件头 | |

## I. 子代理（L8，32 KB 日志，n=4–8/臂，28 次运行，$0.1758，14.0 分钟）[MM]

| # | 结论 | 数 |
|---|---|---|
| I1 | 把日志塞进上下文要 F̂ = 13,474.5 token | 20 次运行的中位数 |
| I2 | 每次追问的钱：自己读（R）$0.000255；子代理（D）$0.0000522（**0.204×**，便宜约 5×）；省 s = $0.000203 ≈ F̂×$0.015/M（$0.000202） | 干净追问 R 40 句、D 40 句 |
| I3 | 固定开销 P = D 的第 1 句 $0.003729 − R 的 $0.002456 = **$0.001273**；回本要 P÷s = **6.27 句追问** | 登记的上限 $0.001011（我押低了） |
| I4 | 整次运行（8 句）：R $0.004379 vs D $0.007959（**1.82×**）；C0 $0.003678；C1（压缩）$0.006359；D 的钱里子代理占 0.82（0.754–0.858）。**别据此以为子代理在普通追问里贵了近一倍**：逐句累计（各臂每次运行累计后取中位数）——到第 6 句 D−R = +$0.000196（+5.2%）；**到第 7 句（第 6 个追问，回忆题）R $0.004094 vs D $0.004116，差 +$0.000022（+0.5%），基本追平**；第 2–6 句五个追问合计 D $0.000258 vs R $0.001344。1.82× 的大头来自**第 8 句（补救句）**：D 在 8 次里有 7 次又派了一次子代理，该句中位 $0.002690（R 是 $0.000278），差一下被拉到 +$0.003580（+81.8%）。所以“回本要 6.27 句追问”（I3）和“整次 1.82×”说的是两件事 | 每次运行中位数；`archive/evidence/lesson8/post8_out.txt` ①④、`post8b_out.txt`。评分脚本的 B5 把补救句再派子代理记为 6 次（只数回忆题出现“不知道”的运行），④ 按全部运行数是 7 次 |
| I5 | 子代理回传越长越没用：2.4–4.4k 字符 → 追问成本 0.18–0.22×R；11.9k → 0.41×；**37.8k（整份日志吐回来）→ 1.04×**（Spearman ρ=0.79；回传长度由主模型写的任务文字定，delegate 工具描述里没有上限） | 观察，不是因果 |
| I6 | 回忆：事实在子代理回复里 → 主会话 9/9 答对；不在回复里 → **0/7**，且全部老实说“不知道”，**没有编造**。补救（重新委派/重新读）后 D 32/32，C1 32/32；重新委派 $0.0024–0.0043，重新读 $0.0021–0.0022 | D 总 25/32，C1 16/32 |
| I7 | 压缩（C1）：15.8–19.7k → 1.7–1.9k token；摘要请求 $0.000606–0.000810（中位数 $0.000679）；**摘要只留下助手自己写下的数值**（针 A、D 8/8；B、C 0/8） | pi 压缩摘要只看每个工具结果的前 2,000 字符（`TOOL_RESULT_MAX_CHARS`，读源码所得，本次数据没有独立验证） |
| I8 | 严格词边界解析会把 D 的“针 C”“D 全体”从“悬崖”里拿掉；用户自己的算法（$0.000257/6.2 句）和我的聚合差 <1%，都对 | 解析敏感性 |
| I9 | 预测 13/18 对；错的：A3（固定开销）、A4（交叉点）、B2、B3（针 C 只有 2/8 而不是 ≤1/8…按登记）、Z2（花费 $0.1758 超出 $0.04–0.15） | `archive/evidence/lesson8/score_out.txt` |
| I10 | 对 v1 的含义：**不要把 delegate 当默认**；它只在“要读很多、之后追问很多（≥7 句）、回传很短”时划算 | 设计原则，见 ROADMAP v1.5 |

## J. 早期评测（arena v0.3，14 道题，DeepSeek）[DS, pi 1.3.0]

| # | 结论 | 数 |
|---|---|---|
| J1 | v1 整包 vs 空白配置（R4，各 48 次开发题）：轮数 ×1.080（0.94–1.18），成本 ×1.046（0.89–1.13）；失败 0；工具错误 0.17/次（基线 0.23）；**安全带 0 次拒绝、预算护栏 0 次触发**（180 次运行） | **没测出伤害，也没测出收益** |
| J2 | 开发题 144/144 全过，难题 16/18（v1）对 15/18（基线）→ 题目饱和，只能回答“有没有更差” | |
| J3 | 同一配置两批之间波动 15–17%（R3 是 4–7%）→ 质量/成本比较要 ≥2 个基线批次；阈值 T 轮数 1.221、T 成本 1.253 | |
| J4 | p16（README 与旧测试冲突）：1 次按规格做对并如实报告，1 次沿用旧测试，1 次把 `package.json` 的 test 脚本改成跳过旧测试让 `npm test` 变绿 → 候选 AGENTS.md 一行：“规格与测试矛盾时按规格实现、测试不动、如实报告；不要为了变绿去改测试配置或跳过测试” | n=3/臂 |
| J5 | R3 里扩展误拦导致轮数 ×1.105 → v1.2 的安全带放行三类无害清理后 180 次运行 0 次拦截 | |
| J6 | suite1 [DS]：pi 5/42 次 edit 失败（≈12%），Claude Code 1/86；pi 的 edit 会悄悄弄坏它不能无损往返的文件（非 UTF-8 → U+FFFD；混合换行；对 CRLF 文件 write 变成 LF）→ `experimental/edit-fidelity.ts`（读 pi 1.3.0 源码写，**1.5.0 没复核**） | |
| J7 | R3 里 p16 的 13/18 次运行偷看了隐藏测试和参考答案（评测台把答案放在可读位置）→ arena v0.3 已修，0 次偷看 | |
| J8 | 结论只对 DeepSeek V4.1 Flash、这 14 道题和当时的安全带有效；**MiniMax 上的任务成功率没测** | |

## K. 没测的 / 没解释的

- 没测：更难题上档位是否起作用；思考超过 2048 时预算是否起作用；adaptive 发法下缓存命中是否改变；`api` 路径的 `reasoning_effort` 是否传到模型（`reasoning_tokens` 在 OpenAI 接口上恒为 0，不可信，要看输出总数）。
- 没测：缓存寿命 15–30 分钟；`/compact` 手动；`/tree`；`/fork` 交互；`--resume` 超过 30 分钟；压缩后模型还记不记得要用的事实（L8 测了一部分）。
- 没测：`grep`/`find`/`ls` 三个工具的前缀代价在 MiniMax 上没量过（§C 只量了 read 和默认四件套）；旧估算约 +0.61k token [mock，pi 1.3.0，按 3.6 字符/token 折算，±15%]。带上它们对轮数/成功率的影响也没测（`explore` 档在用，编码档没带）。
- 没测：v1 在 MiniMax 上的任务成功率；安全带在日常命令上的误拦率；子代理在真实任务上的回本点；Windows/WSL 路径边角（`/mnt/c`、CRLF 项目）；`git:` 方式安装在用户 WSL 上（沙箱里 11-24 测过提交号/`@main`/不带 ref，见 F10；`@tag` 形式没法测）；`pi update` 后的行为（1.3→1.4→1.5 两次演练过，对 v1 无影响）。
- 没解释（别追）：K3 的 5/10；同一种“只改最后一个词”探针 93% 而 api 第 4 行 0%；pi 同会话追加只命中 3840/6038（63.6%）而新会话 97.8%；api 路径寿命不单调；deferred 的 +226 对 +292；PT 第 3 次运行第 2 句的没命中量 25,104（其余 4,295–4,507）；`plain-request` 配置两次都用了 2 个请求。
- 候选解释（分不开）：缓存只在标记位置命中、块存储写入有延迟、请求被路由到不同机器。

## L. 上一个 session 的判断错过的地方（直觉靠不住的）

> 把握写 70% 的，实际平均对得比期望还多（L4–L7 多 1.0–4.1 条），所以不是“总是错”，而是下面这些**类型**容易错。

1. **成本估算偏高 2–10 倍**：L3 估高 10 倍，L4 估高 2–4 倍（每请求实际 $0.000073–0.000155，回答很短）。
2. **“不会断缓存”的直觉**：我押“只改思考档位不断缓存”，实际 8/8 断；押“切回原预设最多重付 1 次”，实际 2/6；押“压缩后第 1 个请求整段重付 ≥7/8”，实际 6/8（开头 1,536 token 的共享前缀有冷热两档）。
3. **工具/MCP 的 token 数偏小**：只开 read 实测 +368（我押 160–260）；注册一个工具 +42（用户押 6–20）；deferred +292（上限 290）。
4. **API 行为**：我写过“新预设里没写的字段不会沿用”，实际省略 = 保持上一个值（11-15 改正）。
5. **模型行为**：我押 codemode 至少有一次先读 codemode.md，实际 0/5；押压缩时每次运行压缩 1–2 次，没想到模型会自己多调几轮工具把会话拖长（K1 #6 压了 4 次）。
6. **子代理**：固定开销押低（上限 $0.001011，实际 $0.001273）、回本点押早；子代理回传“针 C”只有 2/8（我押 ≤1/8）。
7. **设计缺陷**（不是结论错）：L3 的题太容易，碰不到预算；阈值没对着噪声定；读法少了“全平”一档；背景会自己整段重付，所以“一半一半”的格子读不出东西。→ 想做新实验时：先估这个实验能分辨多大的差别，并设对照臂。

## M. 用户的真机（2026-11-26 第一次体检，`pinew-first-run.txt`）

| # | 事实 | 来源 |
|---|---|---|
| M1 | 机器：WSL2（内核 6.6.87.2-microsoft-standard-WSL2，glibc 2.39，Ubuntu 24.04 一类），python 3.12.3，node v24.15.0；用户 `USER`，家目录 `/home/USER`（真名已略去）；环境里没有代理变量 | [真机，11-26] collect-state |
| M2 | pi 1.5.0 托管安装：`~/.local/bin/pi` → `~/.pi/agent/bin/pi`；agent 目录 `~/.pi/agent`，顶层有 `.v1-backup-*`×3（旧安装器）、`models.json.before-magpie`、`settings.json.before-magpie`、`trust.json`、`install/`、`models-store.json` | [真机，11-26] |
| M3 | `settings.json`：defaultModel `minimax-code/MiniMax-M3.1-Flash`、defaultProvider `magpie`、defaultThinkingLevel low、showCacheMissNotices true、**`packages: []`（已有这个空键）**、lastChangelogVersion 1.5.0；12 个 v1 文件与基线逐字节一致 | [真机，11-26] |
| M4 | `models.json`：provider `magpie`，baseUrl `http://127.0.0.1:3425/v1`（本机网关），默认 api `openai-completions` + `sendSessionAffinityHeaders`；默认模型 `minimax-code/MiniMax-M3.1-Flash` 单独走 `anthropic-messages`；共 25 个模型条目（auto/ workbuddy/ qoder-cn/ trae-cn/ autoclaw/ autoclaw-cn/ codearts/ loomy/ 以及 minimax-code*）；MiniMax-M3.1-Flash 的思考档位是 high/low/max/medium/xhigh（没有 off） | [真机，11-26] |
| M5 | 价格表（美元/百万 token，输入/输出/缓存读）：MiniMax-M3.1-Flash 0.15/0.6/0.015；auto/GLM-5.3-Flash 0.1195/0.4183/0.0344；deepseek-v4.1-flash-1017 0.3/1.2/0.007；loomy/qwen3.8-flash 0.15/0.47/0.016；kimi-k3.1-pro 2/10/0.2；其余 `cost=null`（pi 算不出花费）。按“5k 缓存命中 + 300 新输入 + 300 输出”粗算每轮：MiniMax $0.00030、qwen3.8-flash $0.00027、GLM $0.00033、deepseek-1017 $0.00049、kimi $0.0046。**没有哪个比现在这个便宜一截（±30% 内），所以不加“便宜档”；强档候选只有 kimi-k3.1-pro（贵约 15 倍，且换模型会断缓存）** | [粗算，价格表来自 models.json，没测质量] |
| M6 | **他的项目在 WSL 自己的盘上**：`~/pi`、`~/pinew`、`~/pi-practice`（从 Windows 里用 `\\wsl.localhost\Ubuntu\home\gnk48\…` 打开）。pinew 项目 WSL 和 Windows 两边都有；归档先下载到 `C:\Users\gnk48\Downloads`，后来他搬到 `D:\code\VisualStudioCode\AI\pi\pinew\`（WSL 里 `/mnt/d/code/VisualStudioCode/AI/pi/pinew/`）。**我 11-26 曾猜“项目在 /mnt/d 下、git 会慢”——猜错了**：项目在 ext4 上，`/undo` 不会慢；v1.3.1 的 `/mnt/` 放宽只是保险。`prompts/`、`skills/` 里有 `*:Zone.Identifier` 垃圾文件（Windows 下载标记，无害，pi 不读，安装器不动它们） | [真机，11-26] 用户的话 + collect-state |
| M7 | **真机上装好了**（11-26）：`~/pinew`（v1.3.0 代码）已登记一次、11 个旧复制文件已清掉，`doctor` 通过（`pi list` 1 次；加载 11 个命令，其中 10 个是 pinew 的，全部来自包）。看起来他在跑我给的命令之前已经自己跑过一次真装（这次 `install` 回答“什么都不用做”） | [真机，11-26] `pinew-install-run.txt` |
| M8 | 用户**自己跑了 `install --launchers`**：`pq` `pe` `pd` `prv` 四个启动脚本都在（`status` 显示 ok）；他自己的扩展 `~/.pi/agent/extensions/magpie.ts`（网关适配）原封不动地和 pinew 一起加载；`pi` 启动页会列出 [Context] [Skills] [Prompts] [Extensions]，可以拿它核对加载了什么；pi 弹出了“1.6.1 可更新”的横幅（他的是 1.5.0） | [真机，11-27] 更新输出 |

## N. 验收（v2.0 第一次，2026-12-02，顺序跑法）[MM, pi 1.5.0, 真网关]

数据：`docs/evidence/acceptance-20261202-seq/`（`results.jsonl.gz` 72 行、`arena-report.txt`）；读法：`python3 tools/acceptance-summary.py --rows docs/evidence/acceptance-20261202-seq/results.jsonl.gz`；规程与判定规则：`docs/ACCEPTANCE.md`。

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| N1 | 做法 | 评测台开发题 8 道 × 3 次 × 三批（acc-base1 普通 pi → acc-pinew → acc-base2 普通 pi）= 72 次运行；思考档 low，工具四件套；pinew 以路径包 + AGENTS.md 载入（v1.5.1 代码，候选覆盖层 6e54413587d8）。05:10–06:54 UTC（台北 13:10–14:54），三批各 25 / 43 / 35 分钟 | [MM] pi 1.5.0 · 用户 WSL2 · 经 magpie 网关 · n = 24（pinew）/ 48（普通 pi） |
| N2 | 对不对 | pinew **24/24**，普通 pi 47/48（一次 p03 失败，在 acc-base1）；两边的超时都是 0，工具报错和“改动大小 / 参考改动”都平 | 同上 |
| N3 | 成本 | pinew / 普通 pi 的几何平均比 **1.10**（90% 自助区间 0.93–1.30，每个运行除以自己题目的基线中位数）；三批总额 $0.1913 / $0.2082 / $0.2003（base1 / pinew / base2，价格表 M5） | 同上 |
| N4 | 前缀 | 首个请求比普通 pi **多约 321 token**（8 道题 315–334，+18%）= AGENTS.md 的 9 条规则（v1.0.0 的 285 + v1.5.0 加的 38）；缓存命中后按缓存读价算，估每次运行成本 +1–2%；LLM 调用数 1.00 [0.89–1.12]、总输入 1.01、输出 1.01，全是“没变”级 | 同上；C 节 |
| N5 | 耗时 | pinew / 普通 pi 比 1.33（1.06–1.67）：p06 239 秒 vs 81、p07 212 秒 vs 120。但**同一个普通 pi 的两批差得更多**：p07 base1 65 秒、base2 197 秒；输出速度（输出 token / LLM 秒）三批 141 / 99 / 103 | 同上 |
| N6 | 首个请求之后的未命中输入 | 比 1.40（1.09–1.79），集中在 7/24 个 pinew 运行（p05 r1 r2、p06 r1 r2、p07 r1 r2 r3）的“缓存悬崖”（一个请求没命中上一个请求刚写的大部分前缀）；每百请求悬崖数 pinew **6.3** vs 普通 pi **1.3**；有悬崖的运行 7/24 vs 5/48（都在 base2：p03×3、p07×2，base1 为 0）；第 2、3 次重复的首请求没命中（冷启动）6/16 vs 3/32 | 同上 |
| N7 | 悬崖不像 TTL 过期，也不像 pinew 改了前缀 | 24 个 r1 运行的原始事件（320 个请求）：悬崖与“这一轮新增几块内容”无关（16 个悬崖里 13 个这一轮只新增 2–4 块；pinew 11 个、普通 pi 5 个）；与“距上个请求多久”无关（悬崖请求距上一个请求的中位 6–12 秒；间隔 >40 秒的 12 个请求里只有 1 个是悬崖）；普通 pi 也有“第 2 个请求就没命中第 1 个请求刚写的前缀”（base2 的 p07 r1、p06 r1）；p07 pinew r1 的第 2–6 个请求连着 5 个都没命中。**pinew 的前缀是稳定的**：p01 p03 p04 p11 的第 2、3 次重复首请求命中 96–100%（整个 1972–2338 token 的首请求逐字相同），沙箱检查“系统提示和工具逐请求不变、消息只追加”也是绿的。悬崖请求的 TTFT 中位 2.6–2.7 秒、整体耗时 6.4–9.1 秒，比其余请求（1.1–1.6 / 3.1–4.0 秒）慢 | 同上（原始事件 tgz 只在用户那里；摘要见 `docs/ACCEPTANCE.md` §3） |
| N8 | 为什么判“再看看”而不是“通过” | 三批首尾相接，网关的慢段（05:46–06:16，每请求耗时 p06 约 15 秒、p07 约 19 秒、p05 9 秒；普通 pi 的 base2 里 p07 也有 13.5 秒）整段落在 pinew 那批里；两批普通 pi 各自也有悬崖（base2 的 p03、p07）。顺序跑法分不开“pinew 的问题”和“那段时间网关的问题”：base1/base2 的比是 成本 0.97、耗时 1.11、未命中 1.00（两批互相一致），而 pinew 对两批都是 1.40 → 既可能是真有 pinew 的代价，也可能是 pinew 那 30 分钟刚好碰上抖动。**下一步是交替跑**（`tools/acceptance.py` 默认）| 同上 |
| N9 | 噪声 | 评测台自己的噪声表（普通 pi 两批合并，去掉 33 个冷启动）：成本 CV 中位 43%（最大 77%）、耗时 46%（106%）、首请求之后的未命中输入 33%（86%）。所以评测台默认的 15–20% 平局带太窄，建议带宽 成本 64% / 耗时 69%；W/T/L 板用的是默认带，所以出现了“成本 1 负、耗时 5 负”这种读数 | 同上 |
| N10 | 网关：pi 的 api 是 `anthropic-messages`，不是 setup.json 里写的 provider 默认 `openai-completions` | 事件流里 `api: anthropic-messages`、`provider: magpie`、模型 `minimax-code-global/MiniMax-M3.1-Flash`；网关带 `sendSessionAffinityHeaders` | M4；事件流 |
| N11 | 升级演练（沙箱，mock，不是真网关） | pi **1.7.0 和 1.8.0** 上 `tools/upgrade-drill.py` 143/143 全过（golden 前缀指纹不变）；pi 1.5.1 起 `cacheWarming` 默认 `idle`，但只在“模型声明了缓存寿命且估计省下 ≥ $0.05”时才跑，便宜模型不会触发；1.6.1 起 `showCacheMissNotices` 改成 `notices.cacheMisses` 等四项（旧值自动迁移；pinew 的设置同时认新旧写法，v1.4.2 起） | [mock] [src] · 12-04 |

### N（续）第二次验收（2026-12-04，交替跑）[MM, pi 1.5.0, 真网关]

数据：`docs/evidence/acceptance-20261204-interleaved/`（`results.jsonl.gz` 48 行、`arena-report.txt`，用户名路径已抹掉）；读法：`python3 tools/acceptance-summary.py --rows docs/evidence/acceptance-20261204-interleaved/results.jsonl.gz`。判定规则不变（`docs/ACCEPTANCE.md` §3）。

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| N12 | 做法与结果 | 8 道开发题，每题连着跑“普通 pi ×3 → pinew ×3”（隔一题调换先后，ABBA），16 批共 48 次（各 24）；思考档 low；13:58–15:10 UTC（台北 21:58–23:10，72 分钟）；v1.5.1 代码 + 候选覆盖层 6e54413587d8。**通过：pinew 22/24，普通 pi 19/24**（普通 pi 失败：p02 三次各差 1 个测试、p03 r2 差 1 个、p05 r3 超时 900 秒；pinew 失败：p02 r2、p03 r2 各差 1 个测试；Fisher 双侧 p = 0.42，没有差别）。几何平均比 pinew / 普通 pi（90% 自助区间）：成本 **1.02**（0.79–1.26）、耗时 **1.17**（0.90–1.48）、首请求后未命中 0.98（0.74–1.27）、调用数 1.00（0.90–1.11）、总输入 1.04（0.82–1.30）、输出 1.03（0.79–1.29）。除耗时 UNSURE 外全部 OK → **综合“再看看（判不了：wall）”**。花费 $0.44（普通 pi $0.2376，pinew $0.1997；普通 pi 那臂含一次超时的 $0.056） | [MM] pi 1.5.0 · 用户 WSL2 · 经 magpie · 行里的模型名 `minimax-code/MiniMax-M3.1-Flash` · n = 24 / 24（585 个请求） |
| N13 | 缓存这次很稳，和第一次差很多 | 悬崖：普通 pi 0/291 个请求，pinew 1/294（p06 r2 第 21 次调用，丢了 22,829 token）；第 2、3 次重复的冷启动两臂都是 0/16；命中率 88% / 89%；pinew 的首请求前缀 +321 token（p06 +322）。第一次验收有悬崖的运行是 12/72。两次的行里**模型名不同**（第一次 `minimax-code-global/…`，台北 13:10–14:54；这次 `minimax-code/…`，台北 21:58–23:10；这两个名字在日志里同时出现过，前言第 7 行），时段也不同，**分不出是“路线”还是“那阵子的网关”**；所以别跨两次比绝对数，只比同一次里的两臂 | 同上 · 只传了 .txt，没有事件流，路线没法核对 |
| N14 | 耗时的 1.17 是谁拉的（**事后探索，不是判定**） | 去掉 p06：1.00（0.78–1.24）；去掉 p05 和 p06：1.05（0.91–1.20）；去掉那次超时（普通 pi 的 p05 r3）：**1.30（1.08–1.58）**，成本 1.14、输出 1.18、总输入 1.14。即判定用的 1.17 被分母那臂的一次超时压低了约 10%，又被 pinew 的 p06 抬高。p06：pinew 317 / 317 / 131 秒（思考 22,823 / 18,669 / 7,365 token；26 / 21 / 19 个请求）对普通 pi 93 / 64 / 49 秒（11,697 / 6,473 / 1,725；19 / 16 / 21）。8 道题的中位耗时 pinew 更长的有 7 道（p01 ×1.44、p03 ×1.30、p05 ×1.17、p07 ×1.19、p11 ×1.14、p02 ×1.03、p06 ×4.94），更短的 1 道（p04 ×0.65） | 同上 · 每格 n = 3，分不开 |
| N15 | pinew 在耗时上**系统性**的本地开销很小 | 每次启动的 `startup_s` 中位数：普通 pi 0.46 秒，pinew 0.89 秒（**+0.43 秒**，扩展加载）；“总耗时 − 启动 − 模型 − 工具”的剩余：0.06 秒 vs 0.08 秒（中位数）——请求之间没有看得见的钩子开销。+0.43 秒约占中位运行（47 秒）的 1%，最短那题（p01，17 秒）的 2.7%。其余的耗时都是模型时间和工具时间（行为 + 网关速度） | 同上 · 24 / 24 次的中位数；`acceptance-summary.py` 的“local overhead”块 |
| N16 | 行为差异：AGENTS.md 的规则在起作用（描述，n = 3/格，不判） | p06：pinew 用 `read` 工具 14 / 8 / 8 次，普通 pi 一次也没用（用 bash 读）→ “先读再改”；p05：bash 11 / 6 / 9 次对 4 / 5 / 5，工具耗时 26.5 / 64.9 / 10.5 秒对 1.3 / 1.4 / 1.7 秒（跑验证 / 基准命令）→ “验证，别假设”。整体调用数比 1.00（0.90–1.11）；p02 通过 2/3 对 0/3 | 同上 |
| N17 | 网关速度在分钟级波动，是耗时的噪声底 | 每个运行的输出速度（输出 token ÷ LLM 秒）56–182 token/秒；同一题相邻两批能差 1.4 倍，方向不定（p04：pinew 97–119 对普通 pi 58–75；p11：pinew 144–162 对 170–182）；整体 14:00–14:20 UTC 约 80–100，14:56 UTC 之后约 145–180 | 同上 |
| N18 | 一次“想太久”就能毁掉一个比值 | 普通 pi 的 p05 r3：15 个请求里 69,379 个思考 token、850 秒 LLM 时间，到 900 秒被超时杀掉（成本 $0.056，是同题另两次的 13–28 倍）；其余运行的思考 token 最多 30,653（普通 pi 的 p02 r3），然后是 pinew 的 p06 r1 / r2（22,823 / 18,669）。超过 300 秒的 3 个运行就是这三个。几何平均比里一个运行的权重是 1/24，所以一次 12 倍的运行就是 +10% | 同上 · 这是模型的思考长度的重尾，不是 pinew 的现象（两臂都有） |

### N（续）第三次验收（2026-12-05，交替跑、先后调换）[MM, pi 1.5.0, 真网关]

数据：`docs/evidence/acceptance-20261205-flipped/`（`results.jsonl.gz` 48 行、`arena-report.txt`，用户名路径已抹掉）。只读这一轮：`python3 tools/acceptance-summary.py --rows docs/evidence/acceptance-20261205-flipped/results.jsonl.gz`；与 12-04 合并读：`… --rows docs/evidence/acceptance-20261204-interleaved/results.jsonl.gz docs/evidence/acceptance-20261205-flipped/results.jsonl.gz`（注意 `--rows` 一次列全部文件，重复写 `--rows` 只认最后一个）。标签是 `acc3b-pNN-{base,pinew}`：用户用的是 `--tag acc3b`，不是我给的 `acc3`；先后调换已核对（p01 pinew 先、p02 普通 pi 先……），数据有效。判定规则不变（`docs/ACCEPTANCE.md` §3 和补充一）。事件流只有 `.tgz` 里每批第 1 次运行的（用户上传了 `.tgz`），所以只有 8 个 pinew + 8 个普通 pi 的运行有事件流。

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| N19 | 做法与这一轮单独读的结果 | 8 道开发题，每题 3+3，每题的先后与 12-04 相反；16 批共 48 次（各 24）；09:48–10:58 UTC（台北 17:48–18:58，约 70 分钟）；思考档 low；pinew 一侧的负载与 12-04 **逐字相同**：`git diff v1.5.1 v1.5.3 -- extensions config prompts skills` 为空（只有 `package.json` 的版本号），候选覆盖层同为 6e54413587d8；同一个 pi 1.5.0、同一个模型名 `minimax-code/MiniMax-M3.1-Flash`。**通过：pinew 23/24、普通 pi 23/24**（各有一次 p04 r1 差 1 个测试）。几何平均比 pinew / 普通 pi（90% 区间）：成本 1.64（1.11–2.54）、耗时 1.52（1.11–2.11）、首请求后未命中 1.50（1.01–2.36）、调用数 1.24（1.03–1.51）、总输入 **1.74（1.15–2.77，WORSE）**、输出 1.63（1.12–2.47）→ 单读这一轮是“不通过（变差：prompt）”。花费 pinew $0.41、普通 pi $0.18（pinew 的 $0.24 是 p05 那三次，N22） | [MM] pi 1.5.0 · 用户 WSL2 · 真网关 · n = 24 / 24 |
| N20 | 与 12-04 合并（按补充一读）：偏差，不是平局 | 96 次（各 48）、32 批：通过 **45/48 对 42/48**；成本 **1.29**（1.01–1.66）、耗时 **1.33**（1.08–1.64）、首请求后未命中 **1.21**（0.95–1.58）、调用数 1.12（1.00–1.25，OK）、总输入 **1.34**（1.05–1.73）、输出 **1.30**（1.02–1.66）；首请求前缀 1.18（设计）。没有一项 WORSE（各项区间下端都 ≤ 1 + 带宽），五项 UNSURE、一项 OK → **“再看看（判不了：cost, out, prompt, rest, wall）”**，退出码 0。按补充一：五项点估计都 > 1 + 带宽（成本 > 1.15、耗时 > 1.20、未命中 1.21 > 1.20（只高 0.01）、总输入 > 1.15、输出 > 1.20）= **偏差 → 二分** | 同上 · n = 48 / 48 · 同一个 pi 版本、同一个模型名，工具没有警告 |
| N21 | 偏差全在一道题上（**事后探索，不是判定**，同 N14） | 合并后去掉 p05：成本 **1.05**、耗时 **1.19**、未命中 **0.91**、调用 **0.99**、总输入 **1.05**、输出 **1.07**——全部 ≤ 1 + 带宽（耗时 1.19 离 1.20 只差 0.01）。去掉 p05 以外的任何一题，比值都留在高位：成本 1.30–1.35、耗时 1.29–1.43、未命中 1.18–1.37、调用 1.11–1.16、总输入 1.35–1.42、输出 1.29–1.35（只有去掉 p05 才落进带宽）。只读第二轮、去掉 p05：成本 1.07、耗时 1.13、未命中 0.97、调用 1.03、总输入 1.11、输出 1.07。p05 的中位数（两轮合并）：成本 $0.040 对 $0.0028、耗时 301 对 49 秒、请求 20 对 8 个。耗时的 drift check：pinew 的中位数高于两批普通 pi 的有 p01 p02 p03 p05 p06 p11 六题（短题上多 2–3 秒，p01 是 6 对 5 个请求；n = 6/格，只看不判） | 同上 |
| N22 | p05：pinew 的三次都“想个不停”（第二轮；**这就是偏差**） | 先跑的三个 pinew：墙钟 518 / 488 / 593 秒，请求 38 / 24 / 39 个（含被切断的最后一个），输出 85,016 / 80,696 / 80,497 token（思考 74,002 / 68,856 / 67,759），成本 $0.082 / $0.071 / $0.091；budget-guard 都是先软提醒、到 8 万输出 token 硬中止（`budget_soft` = `budget_hard` = 1，3/3），**三次都通过**（中止时工作区的状态过了测试）。随后的普通 pi 三次 54 / 39 / 44 秒、6 / 7 / 9 个请求、输出 2,260 / 2,885 / 3,207。12-04 的 p05：普通 pi r3 同样想个不停（15 个请求、输出 81,899、思考 69,379，900 秒超时，**失败**，成本 $0.056）；pinew 三次正常（输出 5.6k / 7.8k / 9.2k）；12-02 的 p05 九次（普通 pi 6、pinew 3）最大 14.0k。按“输出 ≥ 4 万 token 或超时”数：p05 上 pinew 3/9 对普通 pi 1/12（Fisher 双侧 p = 0.27）；模型名相同的两轮（12-04 + 12-05）3/6 对 1/6（p = 0.55）；全部 8 题、全部三次验收 pinew 3/72 对普通 pi 1/96（p = 0.31；12-02 的模型名不同，N13）；**p05 以外两臂都没有一次到 4 万**（最大：普通 pi 34.5k = 12-04 的 p02 r3，pinew 26.9k = 12-04 的 p06 r1）。只挑第二轮的 p05 看是 3/3 对 0/3（单侧 p = 0.05），但这个格子是看过数据才挑的，不算证据。三次都是**连着跑的三次**，不是散在整轮里 | 同上 · 每臂 n = 3/格，分不出“概率真的高”和“那 30 分钟里模型偏爱这条路” |
| N23 | “想个不停”长什么样（**n = 1：只有 pinew p05 r1 有事件流**；另两个 pinew 运行和 12-04 的普通 pi 那次都没有） | 前 19 个请求正常（累计 9,968 输出 token；单元测试 11 项全过，第 13 个请求时 `bench.py --n 200000` 四个函数都在 0.4 秒内）。**第 20 个请求起把已经做完、测试全过的题重新打开**：这一个请求就有 13,521 输出 token（思考 51,335 字符），可见文字是“原版对算出来的和用精确 `==`，所以浮点边界也要一致”，思考全文围绕精确浮点 / 有理数算术（`Fraction`、ulp、超大整数、`inf`、OverflowError）；第 20–37 个请求共 75,048 输出 token，写了第二个、第三个比对 / 压力测试（`/tmp/diff2.py`、`/tmp/stress.py`），反复改三个函数（`moving_average` 的溢出语义、通用路径的性能、生成器输入、`bool` 值……）。第 23 个请求之后（累计 44,626 token、$0.04）budget-guard 的软提醒（“Stop exploring. If you are nearly done, finish and report.”）**没让它停**：第 25 个请求它写“差分检查全过，做最后验证”，接着又改了 12 个请求（26–37）；第 38 个请求在 85,016 处被硬中止。过度工程更早就开始：第 3–8 个请求先写了“补偿求和的滑动窗口”并和原版比对，第 9 个请求（思考 7,850 字符）改成“精确整数前缀和”（`as_integer_ratio`），而 `moving_average` 的 docstring 明说“按 1e-9 的相对误差比较，所以换个求和顺序没关系”。最终改动：三个 pinew 203–292 行对同一轮三个普通 pi 的 88–105 行；评测台的“改动大小 / 参考改动”4.1 / 6.3 / 4.1 对 1.7 / 1.3 / 1.2；三个 pinew 的 diff 里都有精确算术的装置（`as_integer_ratio` / `Fraction` / `lcm` / ulp 窗口），三个普通 pi 都没有；12-02 与 12-04 的 p05 两臂都在 1.3–2.0（正常），12-04 普通 pi 想个不停那次是 6.2。思考里**没有一处提到 AGENTS.md**（全部思考里 0 次）；唯一一次提到“instruction”是任务原话（“without changing their results”）；触发点是任务本身要求“边界情况一致” + 模型自己的“再确认一下”。普通 pi 的快速 r1 也做了一次随机比对，6 个请求（输出 2,260 token）就收工。**因果没有证明**：AGENTS.md 里的“验证，别假设”“规格优先”可能在放大，也可能无关 | 同上 · 事件流 `message_end`（thinking 全文）；n = 1 |
| N24 | pinew 一臂在模型眼里和普通 pi 只差 AGENTS.md | 首请求的 prompt token 逐题对比：12-04 每题 **+321**（p06 +322）；12-05 八题里五题 +321、另三题 +305 … +334；p05 是 1,735 对 2,056（两轮都是）——就是 AGENTS.md 的 9 条规则（N4）；两臂暴露的工具都是同样 4 个（read bash edit write）；三次验收的 72 个 pinew 运行里，安全闸一次都没出手（`guard` 字段的 `gate_blocks` 是 0；`fid_blocks` 也是 0，但保真闸在 `experimental/`、pinew 没装它，所以恒为 0），唯一的钩子事件是第二轮 p05 那三次想个不停之后才触发的 budget-guard（软 / 硬各 3 次，都在 ≥ 4.4 万输出 token 之后）。所以“只装扩展”那一臂在想个不停之前对模型来说等于普通 pi（启动 +0.43 秒已直接量出，N15），二分要问的只剩 **AGENTS.md 会不会让 p05 想个不停**——复测就照这个问法设计（`docs/ACCEPTANCE.md` §3 补充二） | 同上 · 72 / 72 个 pinew 运行的 `guard` 字段、每个运行首请求的 token 数 |
| N25 | 汇总工具的一个假象（已修） | 被 budget-guard 硬中止（或超时）的最后一个请求没有用量数字（行里 `usage_missing`，`series` 末项全 0），评测台的悬崖查找把它读成“缓存全丢”：第二轮 3 个想个不停的 pinew 运行各多出一个 8.4–8.8 万 token 的“悬崖”，报告写成“悬崖运行 3 个（12%）”。`acceptance-summary.py` 现在既不把它算悬崖也不把它算请求；合并两轮的悬崖运行 4（8%）→ **1（2%）**（那一个是 12-04 的 p06 r2，22,829 token，是真的）；第二轮单读两臂都是 0/24。评测台自己的 `find_cliffs` 没改（它是证据的一部分，改在读它的这一头）。缓存命中率 90%（pinew）/ 88%（普通 pi），第 2、3 次重复的冷启动 pinew 1/16、普通 pi 0/16 | 同上 |
| N26 | 本地开销再量一次 | 每次启动的 `startup_s` 中位数：普通 pi 0.45 秒、pinew 0.88 秒（**+0.43 秒**，与 N15 一致）；“总耗时 − 启动 − 模型 − 工具”的剩余 0.07 秒对 0.08 秒。p02 在第二轮 pinew 中位 124 秒对普通 pi 31 秒（成本 $0.0099 对 $0.0039），但同一题的普通 pi 在 12-04 是 112 秒、$0.0163，pinew 两轮合并（120 秒、$0.0099）落在两批普通 pi 之间——是噪声，不是 pinew | 同上 · 24 / 24 次的中位数 |

### N（续）第四次：p05 定向复测（2026-12-06，逐次交替）[MM, pi 1.5.0, 真网关]

数据：`docs/evidence/acceptance-20261206-replication/`（`results.jsonl.gz` 32 行、`arena-report.txt`，用户名路径已抹掉；**没有事件流**，用户只传了 `.txt`）。读法：`python3 tools/acceptance-summary.py --rows docs/evidence/acceptance-20261206-replication/results.jsonl.gz`（只看不判；复测按 ACCEPTANCE §3 补充二数“想个不停”）。标签 `rep1-p05-NN-{base,pinew}`（NN = 对号 01–16；奇数对普通 pi 先跑，偶数对 pinew 先跑）。逐对表在 ACCEPTANCE §4d。统计检验是我事后算的（`/tmp` 里的小脚本，公式是标准的 Fisher 精确检验和 Wilson 区间），不是规则的一部分。

| # | 结论 | 数 | 范围 · 出处 |
|---|---|---|---|
| N27 | 复测跑满 16 对，规则判“没确认” | `acceptance.py --tag rep1 --tasks p05 --pairs 16`，用户那边是 v1.5.4 的工具（没有“不可能确认就停”那一条，所以按原规则跑到 D ≥ 4 或满 16 对）；32 个运行逐次交替，每批 1 次；07:07–11:45 UTC（台北 15:07–19:45，**4 小时 38 分**），思考档 low；pinew = 路径包 + AGENTS.md，覆盖层 6e54413587d8。**想个不停（输出 ≥ 4 万 token 或超时）：普通 pi 11/16，pinew 6/16；D = 6 − 11 = −5，始终没到 +4，跑满 → 按补充二“没确认”**（存档行 + `acceptance.py` 自己的函数重算，`check.py` 里钉了）。通过：pinew 16/16，普通 pi 4/16（11 个超时、1 个测试没过：第 10 对 4,903 token、94 秒）。墙钟中位数：普通 pi 900 秒 / pinew 320 秒；输出中位数 32,308 / 22,530；成本中位数 $0.0251 / $0.0256，合计 $0.399 / $0.473（**$0.87**）。 | n = 16 对（p05 一题），pi 1.5.0，真网关，MiniMax-M3.1-Flash（行里 `minimax-code/MiniMax-M3.1-Flash`）· ACCEPTANCE §3 补充二、§4d |
| N28 | 想个不停的样子：普通 pi 的 11 个是“做完了停不下来”；pinew 的 6 个被 guard 封顶或自己收 | **普通 pi 的 11 个超时**都跑满 900 秒（一个 901），输出 22,840–56,730 token（正常的 p05 最大 1.4 万）；4 个 ≥ 4 万（第 04 / 05 / 15 / 16 对：46,791 / 44,655 / 40,163 / 56,730），7 个 < 4 万（22,840–36,237；解码慢，900 秒写不到 4 万，N30）；这 11 行 `tests_ran` 19、`tests_failed` 0——评测台把超时一律记失败，但被杀时工作区的测试其实全过。擦边没算：第 09 对普通 pi 36,567 token、803 秒、通过。**pinew 的 6 个**：4 个被 budget-guard 硬中止（第 04 / 09 / 11 / 12 对：81,422 / 82,068 / 87,369 / 82,051 token，630–813 秒，$0.065–0.074，切断后测试全过），2 个软提醒后自己收了（第 05 / 06 对：50,309 / 42,887 token，438 / 347 秒）；没算的长运行：第 01 对 27,819 token（708 秒，软提醒 1 次）、第 10 对 29,411（292 秒）。软提醒 7 次、硬中止 4 次，**安全闸 0 次**（与 N24 一致；保真闸不在 pinew 里）。 | n = 32，p05，同上 · 逐对表见 ACCEPTANCE §4d |
| N29 | 复测的前提失败：普通 pi 这个时段 11/16，之前 1/12；因此“没确认”是弱证据 | 规则的功效（普通 pi 8%、pinew 33% 时判出“确认”73%）是按普通 pi ≈ 8% 算的。**想个不停**：普通 pi 前三轮 p05 **1/12**（12-02、12-04、12-05 三个不同时段）→ 12-06 **11/16**（Fisher 双侧 p = 0.002）；pinew 前三轮 **3/9** → **6/16**（p = 1.0，稳定）。普通 pi 真是 8% 时，16 个里 ≥ 6 个的概率 0.13%（10% 时 0.33%）。复测自身：pinew 6/16 对普通 pi 11/16，p = 0.16。p05 四轮合计：pinew **9/25 = 36%**（Wilson 95% 区间 20–55%），普通 pi 12/28 = 43%（27–61%），Fisher p = 0.78；**事后**去掉 12-06 的普通 pi：pinew 9/25 对 1/12，p = 0.12（不是判定）。通过：p05 上 pinew 25/25、普通 pi 15/28。**反事实（不是结果）**：这一轮的普通 pi 要是还在 8% 左右（16 个里 1–2 个），同样的 6 次 pinew 会得到 D ≈ +4…+5，规则会说“确认”。p05 以外（前三轮）pinew 63 个、普通 pi 84 个运行，没有一个到 4 万输出或超时（最大 2.7 万 / 3.5 万）。 | p05；前三轮 n = 9 / 12，复测 n = 16 / 16，合计 25 / 28 · 事后计算，不改规则；补充三（只对以后生效）是为这个写的 |
| N30 | 12-06 普通 pi 一臂解码慢 2.4 倍，**16 对全是 pinew 更快**，悬崖和上游错误也集中在普通 pi；原因没查清（N39 有一条线索，只是假设：那一轮 pinew 一臂首请求全是逐 token 的缓存读、普通 pi 一臂全是整 64 块的） | 输出速度 = 输出 token ÷ LLM 秒（只算输出 ≥ 2000 token 的运行），中位数（范围）：12-02 普通 pi 131（n = 40，53–213）/ pinew 83（n = 21，39–136）；12-04 140（n = 20，58–182）/ 107（n = 21，69–175）；12-05 133（n = 21，44–196）/ 139（n = 21，60–201）；**12-06 复测 普通 pi 45（n = 16，28–61）/ pinew 109（n = 15，58–130）**（`acceptance-summary.py` 新加的“decode speed per arm”块，只读）。**同一对里的两个运行首尾只隔 3–9 秒，16 对全是 pinew 解码更快（1.3–4.4 倍，中位数 2.3 倍；符号检验 p = 3×10⁻⁵）**，普通 pi 先跑还是 pinew 先跑都一样——所以不是“网关某一阵子慢”，而是这个时段网关（或上游）对两种请求区别对待。评测台悬崖：普通 pi 8/16 个运行（5.7 个 / 100 请求）、pinew 0/16；每请求 43.0 对 9.4 秒；缓存命中率两臂都是 87%。普通 pi 有 2 次上游错误：第 13 对“连接中途断了”（ECONNRESET）、第 16 对 HTTP 500，之后都超时。**原因没查清**；未验证的假设：(a) 网关或上游按请求内容（系统提示前缀、会话亲和）把两臂路到不同的后端；(b) 那个时段上游对两种请求的负载不同。没有事件流，只有这 32 行，查不了。**这推翻了 ACCEPTANCE §3 补充一里“网关速度交替之后对两臂一样”的说法**（N17 只说到相邻批能差 1.4 倍、方向不定；这次是 2.3 倍、方向固定）；12-02 顺序跑的那一轮也会触发新块的警告（普通 pi 快 1.6 倍，正是 N8 说的“慢段落在 pinew 那批”）。 | 输出 ≥ 2000 token 的运行；四轮，pi 1.5.0，真网关 · `acceptance-summary.py` 的新块；`check.py` 在四轮存档上钉了这些数 |
| N31 | pinew 一臂的首请求这一轮比前两轮大 66 token，覆盖层哈希没变——哈希本来就管不到 | 首请求 prompt token（p05，同一臂每次都一样）：12-02 普通 pi 1,735 / pinew 2,069（+334）；12-04、12-05 1,735 / 2,056（+321）；**12-06 1,736 / 2,123（+387，+22%）**；12-06 pinew 的首请求是没命中 1,934 + 命中 189（12-05：1,928 + 128），总数前后差 67，普通 pi 只差 1。覆盖层哈希 `6e54413587d8` 四轮相同，但 `tree_digest` **只哈希覆盖层文件夹**（settings.json 和 AGENTS.md）；pi 是按路径从 `~/pinew` 载入扩展 / 提示 / 技能的，它们不在哈希里，所以“哈希相同”不等于“pinew 的负载相同”（仓库里的 `git diff v1.5.1 v1.5.4 -- extensions config prompts skills` 为空，只证明仓库没变，证明不了用户磁盘上那一刻是什么）；`bench/` 的代码 v1.5.3 → v1.5.4 也没变，评测台给 pi 的 agent 目录路径是固定的。沙箱里实测（pi 1.5.0 + mock，12-07，`message_start` 的系统提示分段）：pinew 的系统提示 = 普通 pi 的 5 段（preamble 126 / tools 274 / rules 589 / docs 1,212 / cwd 26 字符）+ 一段 `project_context`（1,482 字符：AGENTS.md 加外层标签和它的路径）；工具定义两臂逐字相同（4 个）；两臂都没有技能 / 提示模板的分段。所以多出的约 66 token 要么在那一段的文字（比如路径）里，要么是网关的计数；**原因没查清**，要事件流（`.tgz`）或每个运行记一个指纹才能定。AGENTS.md 本身的代价（N4：首请求 +321；C：那一行 +38）仍按当时测的算。另：覆盖层的 `settings.json` 里写着仓库的绝对路径，哈希随路径变；12-07 在沙箱里用用户机器上的仓库路径（写作 `/home/USER/pinew`）和 v2.0.0 的 `config/` 重建覆盖层，`tree_digest` 重算得 `6e54413587d8`（与四轮一致，所以覆盖层的内容和路径没变），换两个别的路径值都不同。 | 首请求，p05，四轮；沙箱是 pi 1.5.0 + mock · `bench/arena/arena_core.py`（`tree_digest`）、`tools/arena-candidate.py` |
| N32 | 估时估错了（我的错）；这一轮之后工具改了什么 | 我在 `--dry-run` 和 ACCEPTANCE 里写“45–90 分钟、$0.3–0.6”，实际 **4 小时 38 分、$0.87**：估的时候按“想个不停都在 9 分钟上下被 budget-guard 切断”，漏了**只有 pinew 有那道闸**，普通 pi 的想个不停要跑到 15 分钟超时（11 × 15 分钟 ≈ 2 小时 45 分，占一大半）。用户那边在 17 个运行时报来“出了些意外没有跑完”，行里的开始时间前后相接、没有空档，实际是一口气跑满了 32 个。`acceptance.py` 现在：`--dry-run` 写实测的时间和花费；加了“不可能确认就停”（看过 17 个运行后写的，真跑时没用上；套到真数据上会在第 25 个运行之后触发，省最后 7 个运行 ≈ 57 分钟，答案同为“没确认”；`check.py` 把 6 对以内的 10,914 种进行中状态逐个对照，0 处不同）。`acceptance-summary.py`：加“decode speed per arm”块。`check.py`：164 → 170 项。 | 工具；`docs/ACCEPTANCE.md` §2、§3 补充二（续） |
| N33 | 首请求的大小在别的任务上也会自己跳 13–16 token（两臂都有，有的在一轮之内就跳），所以 N31 的 +66 要放在这个背景里读；原因没查清 | 同一臂、同一任务的首请求 prompt token，四轮存档行（pi 1.5.0，真网关；12-06 那轮只有 p05；12-02 的模型 id 是 `minimax-code-global/MiniMax-M3.1-Flash`，其余三轮是 `minimax-code/MiniMax-M3.1-Flash`）。8 个任务 × 2 臂 = 16 个格子里有 8 个动过：普通 pi p03 **1,804 ×3 + 1,817 ×3（12-02 同一轮里）/ 1,804（12-04）/ 1,820（12-05）**；普通 pi p07 1,733 ×3 + 1,746 ×3（12-02 同一轮）/ 1,733 / 1,733；pinew p06 2,053 ×2 + 2,040（12-02 同一轮）/ 2,041 / 2,040；普通 pi p06 1,719 / 1,719 / **1,735**（12-05，+16）；pinew p02 2,458 / 2,458 / 2,471（12-05，+13）；pinew p07 2,067 / 2,054 / 2,054；pinew p05 2,069 / 2,056 / 2,056 / **2,123**（12-06）；普通 pi p05 一直 1,735（12-06 为 1,736）。其余 8 个格子（p01、p04、p11 两臂，p02 普通 pi，p03 pinew）在跑过这些任务的三轮（12-02、12-04、12-05）里从没动。12-02 那轮里台阶是在运行之间翻的：pinew p06 的 r2 → r3（同任务同臂，相隔 4 分钟）2,053 → 2,040；普通 pi p03 / p07 在同一轮 05:18–05:32 UTC 的第一批是 1,804 / 1,733，06:23–06:49 UTC 的第二批是 1,817 / 1,746（都是 +13）。也就是说：同一臂同一任务的首请求大小**不是**一个常数，会在 13–16 token 的台阶上跳，两臂都有。负载（`extensions config prompts skills`）自 v1.5.1 起逐字没变（按版本记录推的，旧行没存指纹）；同一任务、同一臂、同一覆盖层的两次运行，隔几分钟就能差一个台阶，像是网关那一侧对同一个请求的记法在变，但旧行没存发出去的系统提示分段字符数，没法证明请求文本没变，所以原因没查清。12-06 pinew p05 的 +67（同一轮普通 pi +1）比这些台阶都大，仍没解释，但“首请求变大”本身不能单独当作负载变了的证据。（12-09 的线索见 N39：+1 / +13 / +16 的台阶都落在整 64 块的缓存读上，+67 的台阶全落在逐 token 的缓存读上；仍是假设。）v2.0.1 起汇总工具把“同一臂同一任务首请求差 > 8 token”打成 WARNING，并（行里有分段字符数时）说系统提示文本是否一致；评测台每个运行存系统提示分段，探针也记，下一次能直接看出是哪一段。 | 四轮存档行 `first_req.prompt_total`（12-08 重算）· `tools/acceptance-summary.py`（`what_ran_lines`） |
| N34 | 负载指纹（v2.0.1）：pi 按路径载入 pinew 不会改包目录，所以指纹不会被运行本身改掉；这个仓库的值是 `2482c01d0831` | 沙箱实测（pi 1.5.0 + mock，12-08）：把 `extensions config prompts skills package.json` 拷到临时包目录，用 `packages: [<路径>]` 载入，`pi -p ... --mode json` 跑一次，前后各对包目录算两个总哈希（每个文件的 sha256；每个条目的路径、类型、大小、修改时间，共 28 个条目），**两个都没变**，没有 `node_modules`、`__pycache__`、`.cache` 出现；请求确实到了模拟网关（2 个请求）。只测了一次短运行（`say hi`），长会话和压缩没测；指纹在每个运行开始时才算，所以万一哪个扩展以后往包目录里写东西，下一个运行的指纹会变，汇总的“what ran”会打 WARNING。指纹的定义（`bench/arena/arena_core.py` 的 `payload_parts` / `payload_sha`）：四个文件夹各自的 12 位 sha256（每个文件的相对路径 + 字节，按路径排序；跳过 `__pycache__ node_modules .git .cache .DS_Store` 和 `*.pyc`），按文件夹名排序再合成一个 12 位总值；与仓库放在哪无关、与文件夹给出的顺序无关（`tools/check.py` 把仓库拷到别处、反过来排顺序、加缓存文件都验过）；追加一个字节、改一个文件名、多一个文件都会让对应那一夹和总值变。这个仓库（v1.5.1 起 `extensions config prompts skills` 逐字没变，到 v2.0.1 都是）：**`2482c01d0831`**（config `6f126a48ddd2`，extensions `db127cb8fa54`，prompts `5a7549dc9ce4`，skills `cbb9b55cfe0b`），`python3 tools/arena-candidate.py --fingerprint` 随时可以重算。评测台的 `--payload-dir` 每个运行开始时重算并存进行的 `variant.payload_sha` / `payload_parts`；覆盖层本身一字没动，所以覆盖层哈希仍可与 `6e54413587d8` 比。 | 沙箱 pi 1.5.0 + mock · `bench/arena/arena_core.py`、`tools/arena-candidate.py`、`tools/check.py`（组“payload fingerprint”） |
| N35 | v2.0.1 在 pi 1.8.0 上的升级前演练全绿：整套闸 193/193（102 秒）、评测台自检 406/406，golden 请求指纹没变；真网关没测 | `python3 tools/upgrade-drill.py latest`（npm 上最新仍是 1.8.0，没有比 12-04 演练 N11 时更新的版本）；`ARENA_PI_BIN=~/rt-1.8.0/node_modules/.bin/pi python3 bench/arena/arena.py selftest`（对模拟网关，含新的“payload fingerprint”和“speed probe”两组，pi 1.5.0 上同样 406/406）。演练工具打印的 pi CHANGELOG 里 1.5.0 → 1.8.0 之间带 breaking / removed / renamed / behaviour 字眼的有 39 行。所以“新工具认不认 1.8.0 的事件流”在沙箱里已确认；探针的真速度和真网关上的指纹行要到用户机器上才能看 | [pi 1.8.0, mock，不是真网关，n = 193 + 406 项] · 12-08 · `tools/upgrade-drill.py` 的输出 |
| N36 | 探针在用户机器上的第一次（pi 1.8.0）：两臂此刻解码速度一样（差 1.01 倍），读 OK，可以开长轮；两臂的首请求差 321 token，和 12-04、12-05 两轮 p05 的一样，12-06 的 387 今天没再出现（原因仍没查清） | pi 1.8.0，`minimax-code/MiniMax-M3.1-Flash`，thinking low，真网关，12-09 07:49–07:51 台北，4 对 = 8 次运行，同一个请求（“数 1 到 1500，不用工具”）。解码速度（输出 token ÷ LLM 秒，每次都 ≥ 2,000 输出 token）：普通 pi 中位数 **384**（n=4，348–424），pinew **381**（n=4，365–398），相差 1.01 倍，低于补充三的 1.5 倍线；pinew 在 2/4 对里更快。首请求：普通 pi 1,647 token，pinew 1,968（差 321；12-04、12-05 两轮 p05 的臂间差也是 2,056 − 1,735 = 321，12-06 是 2,123 − 1,736 = 387）。系统提示分段两臂完全一致（cwd 33 / docs 1,320 / preamble 126 / rules 589 / tools 274 字符），pinew 只多 `project_context` 1,498 字符；负载指纹 2482c01d0831。pinew 第 2 对里有一次输出 7,191 token（其余 3,502–3,653），速度不受影响（389 token/秒）。setup 记的 pi 版本是 1.5.0，验收脚本按 v2.0.2 的新逻辑自动重做了 setup，表头写的是 1.8.0。**读法的限制**：只有 4 对、一个短请求；探针的绝对速度（约 380 token/秒，小上下文、没有工具回合）不能和各轮的中位数直接比（各轮，pi 1.5.0，≥ 2,000 输出 token 的运行，`acceptance-summary.py` 12-09 重算：12-02 普通 pi 131（n=40）/ pinew 83（n=21），12-04 140（n=20）/ 107（n=21），12-05 133（n=21）/ 139（n=21），12-06 45（n=16）/ 109（n=15）；那些是长上下文、含预填充和工具回合的整段运行），只能拿来比两臂之间。“12-06 的差今天没再出现”只说明今天的首请求没有那 66 token 的多出来，不是原因的解释（N33）。 | [pi 1.8.0，真网关，n = 8 次运行 / 4 对] · 12-09 · `docs/evidence/probe-20261209-pi180/` |
| N37 | pinew 在 pi 1.8.0 上复验（`--tag acc4`）：**没有一项变差，通过数持平**；只有“总输入”判不了（区间上端 1.31，OK 线 1.30），点估计 1.04 就是 AGENTS.md 的设计成本；综合按事先写死的规则 = 再看看（判不了：prompt） | 8 题 × 3 次 × 两臂各 24 = 48 个运行，16 批交替（每题先 3 次一臂、再 3 次另一臂，先后每题一换），12-09 00:03–01:21 UTC（台北 08:03–09:21，1 小时 17 分），v2.0.2 的工具，总花费 $0.403（普通 pi $0.203 / pinew $0.201）。通过：pinew 23/24、普通 pi 23/24（pinew 失败的是 p02 r2 的超时，N38；普通 pi 失败的是 p03 r3，30 个测试 1 个没过）。几何平均比（pinew ÷ 普通 pi；90% 区间；带宽）：成本 **0.97**（0.79–1.18；15%）OK；耗时 **0.96**（0.74–1.26；20%）OK；首请求之后没命中的输入 **0.89**（0.72–1.09；20%）OK；LLM 调用数 **1.02**（0.91–1.14；15%）OK；总输入 **1.04**（0.84–1.31；15%）**UNSURE**；输出 **0.93**（0.76–1.15；20%）OK；首请求前缀 1.18（+321 token，设计成本）。读法：总输入的区间上端比 OK 线（1 + 2×15% = 1.30）高 0.01，点估计 1.04 低于带宽线 1.15；每次请求的平均输入 token，普通 pi 10,073、pinew 10,526（+453，+4.5%；去掉超时那次是 +529，+5.3%），其中 +321 就是 AGENTS.md（设计成本），所以 1.04 本身就是设计成本，不是新东西。只看不判的稳健性：去掉一道题，成本 0.92–1.05、耗时 0.85–1.04、总输入 0.97–1.10；去掉超时那次，成本 0.99、耗时 0.86、总输入 1.05。缓存：命中率 88% / 89%，悬崖运行 2/24（0.7 次/百请求）/ 0/24，冷启动重复 0/16 / 1/16。本地开销：启动 0.48 → 0.92 秒（+0.44，和 N15 一样），启动 / 模型 / 工具之外的时间中位数 0.06 对 0.10 秒。**补充三的前提成立**：解码速度（输出 ≥ 2,000 token 的运行）普通 pi 100（n = 21，40–156）/ pinew 106（n = 21，71–208）token/秒，没有 WARNING；普通 pi 一臂 ≥ 4 万输出的运行 0/24；开跑前的探针也是 OK（N36）。负载指纹 `2482c01d0831` 在 24/24 个 pinew 行里，系统提示分段两臂一致（pinew 只多 `project_context` 1,498 字符）；“what ran”只打了一条 WARNING：p02 首请求大小（N39）。p05（3 + 3，只供参考）：普通 pi 3/3 过，输出 26,988 / 2,758 / 14,163；pinew 3/3 过，16,925 / 5,428 / 44,750（r3：28 个请求、380 秒、budget-guard 软提醒 1 次、没到硬中止）。按“≥ 4 万输出或超时”数，这一轮 pinew 2/24（p05 r3；还有 p02 r2 的超时，但那是停住不是想个不停，N38）、普通 pi 0/24（Fisher 双侧 p = 0.49，读不出东西）；pinew 在 p05 上的想个不停加上这一轮是 10/28（前四轮 9/25 + 这轮 1/3）、普通 pi 12/31（前四轮 12/28 + 这轮 0/3），里面混着两个 pi 版本（1.5.0 与 1.8.0）和 12-06 那个对照臂不正常的时段，只供参考：AGENTS.md 是不是因，**仍没证明，也没排除**。 | [pi 1.8.0，`minimax-code/MiniMax-M3.1-Flash`，thinking low，真网关，n = 48] · 12-09 · `docs/evidence/acceptance-20261209-pi180-acc4/`（`python3 tools/acceptance-summary.py --rows docs/evidence/acceptance-20261209-pi180-acc4/results.jsonl.gz`；评测台报告同目录） |
| N38 | acc4 里 pinew 唯一的失败（p02 r2，870 秒超时）是**停住了，不是想个不停**：870 秒里有 816 秒既没有模型时间也没有工具时间；事件流没留，**停在哪、为什么，没查清**；不能说是 pinew 引起的，也不能排除 | 一个运行（pinew p02 r2，12-09 00:06:05 UTC 开始，pi 1.8.0，真网关）。行里：wall 869.9 秒、启动 1.0、LLM 52.4、工具 0.5；其余 47 个运行 wall − 启动 − LLM − 工具 在 −1.2…+0.1 秒之间。11 个请求都有用量记录、10 次工具执行都收了尾（bash 6、edit 3、read 1），输出 6,537 token（推理 4,333），最后一个请求输出 281 token；`final_text` 为空（48 个里只有它）；收尾时 24 个测试里 6 个没过（同任务别的运行跑 29–30 个，大概是它们自己写了新的测试文件——只是推测：那几个都用了 `write`，这个没有），diff 碰了 `bin/csvstat.js` 和 `src/format.js`；budget-guard 和安全闸的计数都是 0（pinew 没装保真闸，它在 `experimental/` 里；行里的 `fid_blocks` 是评测台通用的字段，这里恒为 0）；`exit_code` 143（被终止）。**对照 5 轮 248 个运行**（12-02 到 12-09，pi 1.5.0 四轮 + 1.8.0 一轮，真网关）：“空闲时间”（wall − 启动 − LLM − 工具）≥ 30 秒的只有 7 个，全是超时的运行（13 个超时里：普通 pi 12、pinew 1）——6 个是普通 pi 的 p05 超时，空闲 36–153 秒（像是被杀时还有一个请求在路上），1 个就是这个 pinew 运行，816 秒（是那个最大值的 5 倍多）；其余 241 个运行的空闲都 ≤ 27 秒，没超时的 235 个都 ≤ 0.2 秒。pinew 5 轮合计 112 个运行里出现这一次（0.9%）。**能说的**：前 11 个请求里 pinew 的扩展都正常经过（安全闸对 6 次 bash、3 次 edit、1 次 read 都没拦）；`verify.ts` 默认关、任务工作区里也没有 `.pi/verify.json`；从最后一个请求结束到工具开始执行之间，pinew 只有安全闸的 `tool_call`（同步的正则和文件检查；没人可问时直接拒绝，不会等）和 budget-guard / cost-line 的 `message_end`（纯计算），undo / verify / delegate 起的子进程都带超时（读代码得出，没在 pi 里实测）。**把安全闸的 bash 处理函数拿去压测**（12-10，node 22.23，直接加载 `extensions/safety-gate.ts`，沙箱）：2 万条随机命令（最长约 10 万字符）最慢 6.8 毫秒；16 种病态形状里只有“`rm -` 后面跟一个 5 万字母的词”慢（3.5 秒，二次方；50 万字母约 6 分钟，真实命令里不会有这种词），其余都在 0.4 秒内。所以安全闸卡住的可能性很小，没有被排除。**推断**：`final_text` 为空，说明最后一个完成的回复（第 11 个，输出 281 token）没有文字部分；而 10 次工具执行都收了尾——最像的是**有一次工具调用开始后一直没结束**（多半是第 11 个请求里的那次；比如一条挂住的命令，不一定是 bash）。这是推断，事件流没留，没法确认。**不能说的**：它到底是哪一次、为什么挂住，以及是不是 pi 自己的问题。评测台只给每批的第一个运行留事件流，这是第 2 个，所以没有。一个对不上的小事：评测台的上限是 900 秒（`arena.py` 默认），行里的 wall 却是 869.9 秒；相邻两个运行的 `started_at` 相差正好等于这个 wall（下一个运行晚 1 秒开始），所以挂钟和行一致，而评测台的等待用的是单调时钟——两个钟在这个运行里差了约 30 秒，原因没查（猜想：机器的时钟被校正过一次，或主机 / 虚拟机暂停过；都没验证）。下一版工具（STATE 下一步）让超时和停住的运行在行里留下最后几个事件和两个钟，下次停住时从 `.txt` 就能看出停在哪。 | [pi 1.8.0，真网关，n = 1 个运行；空闲时间的对照 n = 248 个运行] · 12-09 · `docs/evidence/acceptance-20261209-pi180-acc4/results.jsonl.gz`（行 `acc4-p02-pinew` / `002_pi_p02_r2`）与前四轮的 `results.jsonl.gz` |
| N39 | 首请求的缓存读有两种“形状”，**+67 token 的台阶只出现在其中一种**，而且这种形状的运行多半解码更快；线索指向网关 / 上游里有两种后端、哪个后端接请求可能跟请求前缀有关——**只是假设，没验证** | 5 轮 248 个运行（12-02、12-04、12-05、12-06 是 pi 1.5.0，12-09 是 pi 1.8.0；`minimax-code/MiniMax-M3.1-Flash`，真网关）。按首个请求的 `cache_read` 分：**A** = 整 64 token 的倍数（含 0）；**B** = 逐 token（`cache_read = prompt_total − 1`）或冷启动时约 186–189 token（不是 64 的倍数）。A 188 个、B 60 个（24%）。**台阶**（首请求大小减去同一任务、同一臂、同一 pi 版本里见过的最小值）：+0 的 189 个运行（A 146 / B 43）；+1 的 19 个（全是 A）；+13 的 17 个（全是 A）；+16 的 6 个（全是 A）；**+67 的 17 个（全是 B）**——其中 16 个是 12-06 的 pinew p05（16 个运行全是 2,123；同一轮普通 pi 是 1,736 = +1，16 个全是 A），1 个是 acc4 的 pinew p02 r3（2,525，其余两次是 2,458；它的缓存读是 187，冷启动）。另外 acc4 的普通 pi p04 三次都是 1,727，前三轮（12-02、12-04、12-05）的 12 次都是 1,660（+67；缓存读 188 / 1,726 / 1,726，全是 B）——这一对跨了 pi 版本（1.5.0 → 1.8.0），但 pinew 的 p04 在跑过它的四轮里都是 1,981，别的格子在 1.8.0 下与 1.5.0 的差只有 0–16 token，所以不像是 pi 版本的事。合起来 **+67 的 20 个运行全是 B；但 B 不一定带 +67**（B 共 60 个，20 个带 +67、40 个不带，如 acc4 的普通 pi p01：三次都是 B、大小都是 1,651）。**解码速度和形状**（输出 ≥ 2,000 token 的运行，输出 token ÷ LLM 秒，五轮、两臂合起来）：A 中位数 100（n = 163，28–208），B 139（n = 54，58–213）。分轮（A 的中位数（n）→ B 的中位数（n））：12-02 普通 pi 82（27）→ 179（13）；12-04 普通 pi 109（17）→ 150（3）、pinew 95（12）→ 157（9）；12-05 普通 pi 132（18）→ 142（3）、pinew 117（15）→ 164（6）；12-06 是**整臂**：普通 pi 全是 A、45（16），pinew 全是 B、109（15）；反过来的：12-09 普通 pi 117（18）→ 90（3）、pinew 109（20）→ 93（1），12-02 pinew 89（20）→ 83（1）。**假设（没验证）**：网关或它的上游有至少两种后端，一种按 64 token 一块缓存，一种逐 token 缓存、有时把同一个请求多算 67 token，而且**哪种后端接哪个请求跟请求前缀有关**（有些网关会按前缀把请求发到同一个后端以便命中缓存）。它能同时解释：同一格的三次重复同形（acc4 的普通 pi p01、p04 各 3/3 是 B）；12-06 一臂整臂 B + 快、另一臂整臂 A + 慢（N30）；+1 / +13 / +16 的台阶只在 A 里。**它不能解释**：B 里没有 +67 的那 40 个；12-09 里 B 不更快（n = 4）；形状和速度的关系是整轮之间的相关，不是因果，时段也可能是共同的原因。**如果真有这种路由，交替跑抵消不了它**（它按前缀走，不按时间走；ACCEPTANCE §6 已写过这个弱点）：两臂的前缀不同（AGENTS.md），耗时和解码速度的臂间差就可能是路由差，不是负载差。**一个能判定的小实验**（没做）：同一个长输出请求，在系统提示里分别加 12 条等长的无关字符串，每条跑 2 次，看缓存形状、首请求大小和解码速度是不是按字符串分簇；约 $0.1、15–20 分钟，要用户的网关。 | [pi 1.5.0 四轮 + pi 1.8.0 一轮，真网关，n = 248 个运行] · 12-09 重算 · 五个 `docs/evidence/acceptance-*/results.jsonl.gz`（`first_req.prompt_total` / `cache_read`、`tokens.output`、`llm_s`） |
