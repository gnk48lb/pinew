# STATE — 上一个工作段停在哪

**每个工作段结束前更新这一页**（它是下一个 session 接上的唯一入口）。只写现状和下一步，历史看 `git log` 和 `CHANGELOG.md`。

- 最后更新：2026-12-11 · 更新者：主力工程师 session（云端会话；v2.0.3 之后没发版：离线重算了 p05 想个不停（FACTS N40）、沙箱演练了 pi 1.9.0 / 1.9.1（N41 / N42）、修了升级演练脚本的一处误判、复核了 edit-fidelity（N43 / N44）；只动 `tools/`、`experimental/` 和 `docs/`，进模型请求的东西一字没动）
- 当前版本：**v2.0.3**（发版提交 `Release v2.0.3`；`package.json` 2.0.3；CHANGELOG 有条目；v2.0.3 只加验收工具的停住 / 超时记录和汇总的两块输出；v2.0.2 只修探针/验收脚本在 pi 升级后标错版本；v2.0.1 起：相对 v1.5.4 只动了 `tools/`、`bench/`、`docs/`、`package.json`，进模型请求的东西一字没动，前缀 +0；`extensions/`、`config/`、`prompts/`、`skills/` 自 v1.5.1 起逐字没变，负载指纹 `2482c01d0831`，FACTS N34；v2.0.0 = 验收结案，v2.0.1 = 验收工具补丁）。真机：`~/pinew` 12-09 07:50 拉到 `94a6732`（v2.0.2 + 一个只改文档的提交；输出核对过：快进 eb0e8b4 → 94a6732、12 个文件；**v2.0.3 他还没拉**，只动工具，下次开长轮前和那条命令连着拉），**pi 已在 12-08 18:38 升到 1.8.0**（他贴的输出：`Updated pi from 1.5.0 to 1.8.0`、`1.8.0`）；**不需要重装**；`bench/arena/configs/setup.json` 已被验收脚本重做（pi 1.8.0，12-09 07:49）（装进 `~/.pi/agent` 的东西最后一次变动在 v1.4.1）；pi 登记的包路径指向 `~/pinew`。`pinew.py status` 写的“已装 v1.4.1”是指装进 `~/.pi/agent` 的东西（AGENTS.md、设置、启动脚本）。基线 v1.0.0 = `8e9114f`，哈希在 `docs/baseline/v1-SHA256SUMS.txt`（有意改动登记在 `docs/baseline/intentional-changes.txt`）。**12-09 跑完 pi 1.8.0 复验（acc4，08:03–09:21 台北）：没有一项变差，通过 23/24 对 23/24，只有总输入判不了（ACCEPTANCE §4e、FACTS N37）；他每天用的现在是 pi 1.8.0 + pinew v2.0.2，手感与 v1.5.4 一样（负载一字没动）。**
- **会话环境（12-03 起）**：云端会话，`add_repo(…, access="push")` 成功，`git push origin HEAD:main` 能推（HANDOFF §5.23）；GitHub 的 `main` 已追到发版提交，仓库是公开的，所以用户那边 `pinew.py update`（git 模式）能直接拉，不用 tar.gz。（v1.5.1 的更新器会拒绝“有未跟踪文件”的仓库，所以 v1.5.1→v1.5.2 那一跳用的是 `git -C ~/pinew pull --ff-only origin main`；v1.5.2 起 `.gitignore` 和更新器都已修好，之后的拉取不再有这个问题。）沙箱：pi 1.5.0 在 `~/rt`，`. dev/env.sh` 后 `python3 tools/check.py`；npm 上 pi 最新 1.8.0（12-04），用户还是 1.5.0，他说我让升再升。
- 用户 WSL 上 pinew 的状态：**已装好**（11-26，FACTS M7），12-02 跑完 v2.0 第一次验收（FACTS N）；`collect-state` 12-03：pi 1.5.0、包登记 1 次、旧复制品 0、AGENTS.md/设置 in sync、`pq/pe/pd/prv` 在。他的项目在 WSL 盘：`~/pi`、`~/pinew`、`~/pi-practice`；归档放在 `/mnt/d/code/VisualStudioCode/AI/pi/pinew/`（FACTS M6）。

> **推进规则（用户 11-23 定、11-25 重申）**：没有“先用一两周、攒摩擦再做”的门槛；按 `ROADMAP.md` 的顺序 v1.1 → v1.2 → … → v2.0 → v3+ **连续推进**；他报摩擦就记 `FRICTION.md` 并插队；验收用可测标准；只有“要他拍板的事”或“要他在 WSL 里跑一条命令才能继续的验证”才停下来等；结束这一轮之前先把不依赖他的活做完。

## 本轮做完的（各有 `Release vX.Y.Z` 提交，说明在 CHANGELOG）

- **v1.1.0 机制**：`tools/pinew.py`（status / install [--dry-run] / update [--from auto|文件|目录] [--to] / undo / doctor）、`tools/check.py`（回归闸）、`tools/smoke.py`（真机首请求前后对比）、`tools/golden/`；`preset.ts` 读包内 `config/presets.json`。前缀 +0。
- **v1.2.0 开局多档位**：quick/explore/deep/review 四档（每档一行说明）、`--thinking` 以命令行为准、中途 `/preset` 不再关 MCP、`install --launchers` 写 `pq/pe/pd/prv`（可选，undo 能删）、`tools/measure-tiers.py`。无预设时前缀 +0；带档位时 quick +84、review +179（mock 估算）。
- **v1.4.0 计划模式**：`extensions/plan-mode/`（官方 plan-mode 的改版：`/plan`、`/plan 任务`、`pi --plan`、`/todos`、执行/修改菜单；白名单补了 `find -delete`、`curl -o`、`sed -i`）；删 `prompts/plan.md`；AGENTS.md 加“规格与测试矛盾按规格、测试不动”一行（**每个会话前缀 +46 token mock 估算，真机上约 +41**）。待办工具 / 验证闭环顺延为 v1.4.2 / v1.4.3。
- **v1.5.0 助手 delegate（默认关）**：`delegate.ts`——空上下文助手进程（只读四件套、同模型、thinking low）只把最终回答还给主会话；回传 6000 字符封顶并声明截断、附上助手读过的文件清单（缺细节去读文件，别再派一次，FACTS I4）、用量计入页脚（F4）、每会话 ≤8 次/并发 3/每个 300 秒；`pi --delegate` 或 `/delegate on` 才出现（关着前缀 +0，开着约 +125 token mock 估算）。`check.py` 139 项。lesson 8 口径的真网关验收未做。
- **v1.4.2 验证闭环 + 升级演练**：`verify.ts`（默认关；`pi --verify` / `/verify <命令>`；改完文件收工前跑检查命令，没过把输出交回去最多 2 轮；前缀 +0）、`tools/upgrade-drill.py`（沙箱装候选 pi 版本跑整套闸；pi 1.6.1：114/114 绿，FACTS F24）、pi ≥1.6.1 的 `notices` 设置兼容、mock 支持条件步骤。`check.py` 127 项。待办工具顺延 v1.4.3（优先级低）。
- **v1.4.1 更新器**：`update --from` 把活**移交给新版自己的 `pinew.py`**（新版自己判断新树是否可接受、自己换文件夹），新增 `--repo-dir`。起因：演练真机更新时，**已装的 v1.3.0 更新器会拒绝新树**（它不认识“`prompts/plan.md` 是有意删除”）。**已装的旧代码改不了，所以第一次升到 1.4.x 用“解压到临时目录 → 新代码 `--repo-dir ~/pinew update --from 临时目录`”**。教训：改更新器的校验规则时，要想想已装的旧更新器会不会拒绝新树。
- **v1.3.1 真机体检后的补丁**：`update --from auto` 记住归档文件夹（`--inbox`）、`undo` 在 `/mnt/` 下时限放宽并提示慢、`smoke.py` 不再把失败请求当成 0 token。
- **v1.3.0 撤得回 + 每轮花费**：`undo.ts`（`/undo`、`/undo redo|list|force`，git 检查点在 `refs/pinew/cp/`）、`cost-line.ts`（状态栏每轮一行 + `/cost`）。前缀 +0。

## 已验证（沙箱：pi 1.5.0 + `dev/mock_gw.py`，2026-11-26；mock 不是真网关）

- `python3 tools/check.py` **97 项全绿，约 55 秒**：包加载（`doctor`：命令都来自包）、四档的工具/指令/思考预算、`--thinking` 优先级六种组合、MCP 经 `/preset` 不丢、安全带拦 `rm -rf old`、3 次请求的会话前缀严格只追加、system+tools 指纹与复制式 v1 **逐字节相同**、基线/密钥/邮箱卫生、安装器场景（全新 / 复制式 v1 / 改过的 v1 / 用户自己的文件 / **kill -9 打断在每一步** / 仓库有新版 AGENTS.md / `update --from` 归档与 `auto` / git 的发版标记更新与退回 / 拒绝场景 / 启动脚本 / status）、`/undo` 18 项（含 HEAD 守卫、非 git、超时、未跟踪文件上限、3 万文件仓库）、每轮花费 4 项（`/cost` 与 pi 的 `get_session_stats` 对得上）、烟测 2 项（含“网关挂了必须报失败、不能记成 0 token”——第一条命令演练时抓到的）。`undo` 后目录与安装前逐字节一致。
- 3 万文件仓库上：一次检查点约 0.06 s，整个 `/undo` 约 0.7 s（沙箱本地盘）。

## 已验证（真机，2026-11-26，用户的 WSL2；真网关 minimax-code/MiniMax-M3.1-Flash，pi 1.5.0）

- 体检、`status`、`install --dry-run` 的计划与真实状态吻合；**正式安装成功**，`doctor` 通过（命令都来自包，没被旧复制品盖住）；**前缀装前装后一样**（1,902 → 1,901 token，FACTS C 末行）。
- 四档真实前缀（FACTS G11）：quick +77（≤150 ✓）、explore −5、deep +52、review +212；grep/find/ls +571。
- 价格表核对：pi 报的花费 = token × `models.json` 价格（到 7 位小数吻合）。
- **11-27 更新链在真机上全程通过**（用户贴了完整输出）：新版更新器从暂存目录换掉 `~/pinew`（旧的留成 `pinew.prev-20261127-081328`）→ `install` 只放 AGENTS.md（读回核对）→ `doctor` 通过 → `undo`（AGENTS.md 退回旧的）→ 再 `install` → `doctor` 通过。**AGENTS.md 新增那一行的真实代价：+38 token**（1,901 → 1,939，真网关）。`status`：登记一次、无旧复制品、3 条事务（11-26 的首次安装、被撤销的、重装的）。
- **TUI 试玩**：用户回“好”。贴出的屏幕显示：启动页的 [Context]/[Skills]/[Prompts]/[Extensions] 列表正确（`/plan` 模板没了、`plan-mode` 扩展在、他自己的 `magpie.ts` 一起加载）；模型按要求写了 a.txt 和 b.txt；状态栏我们的那一行出现：`本轮 $0.00006 · 命中 96% · 入 2.3k / 出 24 · 本条消息 3 轮 $0.00046`。屏幕里 “Preset cleared, defaults restored” 出现两次、页脚没有 quick——那句只在 `/preset` 选了 `(none)` 或循环切档时打印，应是试 `/preset` 时点到了 `(none)`；没报别扭，只记观察。
- **他已自己装了启动脚本**（`install --launchers`：pq/pe/pd/prv，FACTS M8）。

## 没验证（别当成已知没问题）

- **验证闭环、`delegate` 在真模型/真 TUI 上的样子**（沙箱只有 mock 的脚本化模型）：`.pi/verify.json` 的确认弹窗、真模型收到“检查失败”后是否去修而不是改测试、按 Esc 是否拦住；`delegate` 在 MiniMax 上是否老实按“回答 + 文件清单”用（lesson 8 的追问成本/回本验收没做）。
- **计划模式在 MiniMax 上的表现**：会不会按 `Plan:` + 编号写、执行时写不写 `[DONE:n]`（进度条靠它）。
- AGENTS.md 新增规则的**效果**（p16 式小题 + 对照臂没做）。
- `/undo` 在他真实项目里（ext4，应当很快）；换行转换；`--continue` 之后 `/undo`。
- **pi 1.6.1 在真网关上**：只在 mock 上演练过（FACTS F24）。他还没升，也不必升。
- **v2.0 验收已结案（2026-12-07）：通过，带说明 → `Release v2.0.0`**（四次评测，pi 1.5.0，真网关；FACTS N，`docs/ACCEPTANCE.md` §4–§5）。合并 96 次（12-04 + 12-05）：通过 45/48 对 42/48，没有 WORSE，五项 UNSURE 且在带宽之上，**全在 p05**；p05 定向复测（12-06，16 对）按事先写死的规则“没确认”（普通 pi 11/16、pinew 6/16 想个不停，D = −5），**但那个时段普通 pi 一臂不正常**（16 对全是 pinew 解码更快，中位 2.3 倍，一对里两个运行只隔 3–9 秒；11 次超时；原因没查清，N30），所以是弱证据，**不等于排除**。**没验证的**：p05 型想个不停是不是 AGENTS.md 引起的（pinew 在 p05 上 9/25 = 36%，被 budget-guard 封在约 8 万 token，25 次都通过；普通 pi 正常时段 1/12）；普通 pi 为什么在那个时段慢（N30）；pinew 首请求这一轮比前两轮大 66 token（N31，覆盖层哈希管不到；N33：首请求在别的任务上也会自己跳 13–16 token，所以“变大”本身不能当作负载变了的证据；v2.0.1 起每个运行都存负载指纹和系统提示分段，下一次能直接看出是哪一段）。证据 `docs/evidence/acceptance-{20261202-seq,20261204-interleaved,20261205-flipped,20261206-replication}/`。
- **pi 1.8.0 复验（acc4，12-09）**：8 题 × 3+3、48 个运行、$0.403，没有一项变差；总输入 1.04（0.84–1.31）差 0.01 判不了，不加轮（§4e 第 3 条写了为什么，是看过数据后定的）。**没验证的**：(1) pinew p02 r2 停住 816 秒（没有模型 / 工具时间；事件流没留；N38），停在哪、是不是 pinew 引起的都不知道，5 轮 112 个 pinew 运行里出现 1 次（v2.0.3 起行里会留下停在哪，下一次停住就能读出来；读代码加模糊测试看，是安全闸卡住的可能性很低，N38，但没有证明是什么）；(2) 首请求 +67 token 的台阶 20/20 落在逐 token 缓存读上、这种形状多半解码更快——可能是网关里两种后端、按请求前缀选（N39，**只是假设**；若成立，交替跑抵消不了臂间的耗时差）；(3) p05 想个不停是不是 AGENTS.md 引起的仍没证明也没排除（这一轮 pinew 1/3、普通 pi 0/3）。证据 `docs/evidence/acceptance-20261209-pi180-acc4/`。
- v1.4.3（待办工具，优先级低，可能直接砍）、v3+ 一律没做。

## 下一步（按顺序）

1. ✔ **pi 1.8.0 复验做完了**（12-09：拉 v2.0.2 → 探针 OK → `--tag acc4`；ACCEPTANCE §4e、FACTS N37–N39）。退回 pi 1.5.0 = 把 `~/.pi/agent/current-version` 改回 `1.5.0`（HANDOFF §2）。**pi 1.9.0（12-09）和 1.9.1（12-10 21:52 UTC；现在他跑 `pi update` 会直接装到 1.9.1）沙箱演练都做了：pinew 的功能检查全过。1.9.0 的黄金指纹不变、评测台自检 419/419（FACTS N41）；1.9.1 起 pi 自己的系统提示多一小节 `<model>`，每次请求约 +30 token、两臂一样、pinew 比原版仍 +46（N42，评测台自检也是 419/419）。他不用升；想升就 `pi update`，升完在真机上跑 `python3 tools/smoke.py record <标签>`；整轮复验（acc5）到他真要升时再定。现在没有要用户做的事。**
2. ✔ **v2.0.3 验收工具补丁做完了**（12-10，`Release v2.0.3`；只动 `tools/`、`bench/`、`docs/`，前缀 +0，负载指纹仍 `2482c01d0831`）：行里多 `timeout_s`、`wall_mono_s`（单调钟）、`last_event_s`，超时或最后一个事件之后静默 ≥ 60 秒的运行多 `stall`（没结束的工具调用、有没有没答完的模型回答、最后 8 个事件；路径抹成 `~`、密钥盖掉）；汇总多“stalls”块（停住 vs 想个不停）和首请求缓存读形状行（FACTS N38–N39，CHANGELOG [2.0.3]）；自检 407 → 419 项、`check.py` 195 → 212 项，全绿。（发版之后又加了 p05 计数钉 4 项、升级演练分拣测试 3 项、delegate 默认关拆成两项，又加了 edit 失败率计数钉 3 项、实验文件逻辑 2 项，12-11 起 `check.py` 共 **225** 项，pi 1.5.0；这些只动了 `tools/` 和 `experimental/`，**还没发版，下次发版时写进 CHANGELOG**。）评测台代码变了 → **下次开长轮前会先重跑一次免费自检（约 3–4 分钟）**；用户要到下次开长轮才需要拉它（拉取和那条命令连在一起）。
3. **v2.1 p05 型想个不停的缓解**：**离线分析做完了（12-10，FACTS N40，`check.py` 钉了计数）——两臂比例差不多（pinew 10/28、普通 pi 12/31，方向随轮次翻转），想个不停的运行 75–93% 是推理 token，pinew 的 10 个切断时测试都过了；没有找到值得改负载的依据，暂不做。** 触发条件：FRICTION 里有人报，或以后哪一轮整轮里 p05 在 pinew 一臂明显多于普通 pi 且探针没打 WARNING；到时才另起 `--tag`、逐次交替复测（先过补充三）。
4. **（可选，要用户的网关，一条命令，约 $0.1、15–20 分钟）N39 的路由小实验**：同一个长输出请求，系统提示里分别加 12 条等长的无关字符串，每条 2 次，看缓存形状、首请求大小、解码速度是不是按字符串分簇。要先写这个小工具（可以并进 `--probe`）；到时我先说花费和对机器的影响再请他跑。
5. 不依赖用户的 v3+ 候选（ROADMAP，按表的顺序）：压缩/交接前先量真实会话长度（要他跑一条只读命令时再说）、MCP 的暴露方式表、安全带拦截日志。FRICTION 有报就插队。（✔ **edit-fidelity 复核做完了（12-11，FACTS N43、N44）**：MiniMax 上 edit 拒绝率约 3.7%/次、看不出对通过率的影响；“混合换行被改写”只在 pi ≤ 1.5.0 发生（pi 1.5.1 修了），Latin-1 文件被 edit 弄坏、对 CRLF 文件 write 变 LF 三个版本还在；实验文件已改成默认不拦混合换行；**不装进 `extensions/`**——要等真例子：FRICTION 里有人报文件被改坏，或让他跑一条只读命令数项目里的非 UTF-8 / CRLF 文件，再用 p17 在真网关上比一次。）
6. v1.4.3 待办工具（低优先级，可能直接砍）。

## 等用户的

- 没有。（acc4 已跑完、读完；下次要他动手的是开下一轮长轮或路由小实验，到时我先说花费和对机器的影响，一次一条。）

## 开放问题（只有用户能答；一次一个，二选一；他没回就先做不依赖答案的部分）

- ~~启动脚本还是 alias~~：他已自己装了启动脚本，不用问了。
- ~~pi 什么时候升到 1.8.0？~~ 已升（12-08 18:38），复验已做（12-09，acc4：没有一项变差）。不用再问了。
- 他日常主要拿 pi 做什么？（改自己的项目 / 写脚本运维 / 读别人的代码 / 混合）→ 微调档位的指令，不阻塞。
- ~~`pi --list-models` 有没有更便宜的备选模型~~：已看（FACTS M5），没有便宜一截的，不加便宜档。**可选**：要不要一个“强档”（kimi-k3.1-pro，贵约 15 倍，换模型会断缓存）？默认不加。
- （可选）旧仓库 `gnk48lb/pi` 归档；GitHub 上的 `auto-tag.yml`。都不影响功能。

## 工作段日志

| 日期 | 谁 | 做了什么 | 停在哪 |
|---|---|---|---|
| 2026-11-22/23 | 教学 session（交接） | 搭 `pinew`：包外壳 + 基线 + 实验室脚本 + 评测台 v0.3 + 模拟网关 + 证据；写 HANDOFF / FACTS / ROADMAP / STATE / OLD-REPO-MAP；沙箱验证包加载、安全带、预设；发现并记录双装崩溃与 `--preset` 静默无效 | v1.0.0；v1.1 一行没写 |
| 2026-11-23/24 | 教学 session（按用户反馈修订） | **去掉“先用一两周再攒摩擦”的门槛**（推进规则，ROADMAP/HANDOFF/OPENING_PROMPT/STATE 统一）；p16 口径统一成“按规格实现、测试不动、如实报告”；新记 `--preset` 盖 `--thinking`（G7）、`compat` 照样生效（F9，更正了 HANDOFF §5.9）、`agent_before_settle`（F8）；FACTS 的 suite1/think-low 标签按日期改准、I4 补逐句累计；跨账号说明；ROADMAP：v1.1 非包文件同步约定、v1.2 不单列 `plan` 档并评估 `grep/find/ls`、v1.3 检查点改按用户消息 + 每轮花费一行、v1.4 采用 `plan-mode` 并以 `agent_before_settle` 做验证闭环；`collect-state.py` 补打模型级 `compat`；`seed-check.sh` 加 G7 检查 | v1.0.0；v1.1 一行没写 |
| 2026-11-24 | 教学 session（推送） | 用户装好 Claude GitHub App 后，`main` 推上 `gnk48lb/pinew`（`git ls-remote` 核对过）；推 tag `v1.0.0` 被 403（`POST git-receive-pack`，同一接口推分支是 200；连试 4 次一样），后来查到官方文档写明这是云端会话 GitHub 代理的有意限制（FACTS F11），没绕——记进 HANDOFF §5.17；发版标记改成“`Release vX.Y.Z` 提交 + 版本号 + CHANGELOG”（ROADMAP 规则 6、v1.1 “版本怎么认”）；实测 `pi install git:…` 的提交号/`@main`/不带 ref 三种写法（FACTS F10）；备好可选的 `tools/github/auto-tag.yml`（用户在网页上粘一次才生效）；新账号的第一个会话是普通聊天（没有 `add_repo`，只能要附件）→ `OPENING_PROMPT.md` 重写成“云端会话 claude.ai/code 选仓库”，`.claude/CLAUDE.md` 加了常驻规则 | `main` 在 GitHub 上；远端没有 tag；v1.1 一行没写 |
| 2026-11-24 | 教学 session（改附件模式） | 用户新账号是免费版（云端会话不可用：官方文档 + Engadget）→ OPENING_PROMPT 改成“新开普通对话 + 传附件 + 粘开场消息”，HANDOFF §8 加附件模式，ROADMAP v1.1 加 `update --from <tar.gz>` 与 Downloads 路径，FACTS F12；重新打包 `pinew.tar.gz`/`pinew.zip` | 等用户在新账号开第一个会话；v1.1 一行没写 |
| 2026-11-26 | 主力工程师 session（附件模式） | **v1.1.0**：`tools/pinew.py`（status/install/update/undo/doctor；迁移复制式 v1、登记包、放 AGENTS.md、合并设置；journal+原子写+读回；undo 逐字节还原）、`tools/check.py`（56 项回归闸）、`tools/smoke.py`、`tools/golden/`、`preset.ts` 读包内 presets（FACTS F13–F16）；文档 CHANGELOG/README/ROADMAP/HANDOFF/FACTS 同步 | v1.1.0 发版；等用户在 WSL 上跑第一条命令 |
| 2026-11-26 | 主力工程师 session（附件模式） | **v1.2.0**：四档预设 + 说明、`--thinking` 命令行优先（G8）、`/preset` 不关 MCP（G9）、`install --launchers`、`measure-tiers.py`；**v1.3.0**：`undo.ts`（git 检查点，refs/pinew/cp/）、`cost-line.ts`；`check.py` 增到 97 项（含 Rpc 测试台、3 万文件仓库）；FACTS G8–G10、F17–F20；日期统一为 11-26 | v1.1–v1.3 发版；v1.4 起未做；等用户在 WSL 上跑第一条命令 |
| 2026-11-26（晚） | 主力工程师 session（附件模式） | 用户第一次真机体检回来（FACTS M、C 末行）：计划吻合；发现归档在 D 盘、项目大概率在 /mnt/d → **v1.3.1**（`--inbox` 记忆、`undo` /mnt 时限与慢提示）；演练第一条命令时抓到 `smoke.py` 把失败请求记成 0 token 并修了；FACTS 加 C 末行与 M 节 | v1.3.1 发版；等用户跑正式安装命令 |
| 2026-11-26（深夜） | 主力工程师 session（附件模式） | 用户回传真机安装输出：装好、doctor 通过、前缀 1,902→1,901、四档真实前缀（FACTS C 末行、G11、M6 更正、M7）；ROADMAP v1.1/v1.2 标记更新 | 下一步：用户在 TUI 里试玩；我继续 v1.4 |
| 2026-11-26（深夜） | 主力工程师 session（附件模式） | **v1.4.0**：采用并改造官方 plan-mode（唯一计划入口，删 `prompts/plan.md`，补白名单漏洞）、AGENTS.md 加规格/测试规则；`check.py` 108 项（+6 plan）；FACTS F22–F23；黄金指纹重录（+46 mock token） | v1.4.0 发版；等用户在真机更新并试玩 |
| 2026-11-26（凌晨） | 主力工程师 session（附件模式） | **v1.4.1**：演练真机更新时发现已装 v1.3.0 更新器会拒绝新树（声明过的删除）→ `update` 移交给新版 `pinew.py` + `--repo-dir`；`check.py` 114 项；待办 v1.4.2、验证闭环 v1.4.3 | v1.4.1 发版；等用户跑更新链并试玩 |
| 2026-11-27 | 主力工程师 session（附件模式） | 用户回传真机更新输出（更新链全过，AGENTS.md +38 token，TUI 试玩“好”）；**v1.4.2**：`verify.ts` 验证闭环、`upgrade-drill.py`（pi 1.6.1：114/114 绿）、pi 1.6 设置兼容；`check.py` 127 项（测试台去掉一个时序抖动）；HANDOFF 新增 4 条坑（`!` 历史展开、旧更新器拒新树、只在明确要求时才贴输出、用户目录）；FACTS F23–F24、M8 | v1.4.2 发版；等用户跑一条更新命令回一句话 |
| 2026-11-27（下午） | 主力工程师 session（附件模式） | 用户回“一切正常”（v1.4.2 的 `update --from auto --inbox` 真机通过）；**v1.5.0**：`delegate.ts`（默认关的助手工具，回传封顶/文件清单/用量计入/次数并发超时上限）、`preset.ts` 保留已开的 delegate、mock 支持条件步骤列表；`check.py` 139 项；`measure-tiers.py` 加 `--delegate` 行；FACTS F25 | v1.5.0 发版；下一步我准备 v2.0 评测台子集 |
| 2026-11-27（傍晚） | 主力工程师 session（附件模式） | **v1.5.1**：v2.0 验收工具（`acceptance.py` 可续跑、`arena-candidate.py`、MiniMax 价格进评测台、`update` 带走 `bench/arena/{configs,runs}`、`.gitignore` 加 configs）；评测台干跑通过（FACTS F26）；`check.py` 143 项 | v1.5.1 发版；等用户跑验收命令并上传结果 |
| 2026-12-03 | 主力工程师 session（云端会话，新接手） | 用户说上一个 session 老被截断、让我接着做：**没有重来**，在 v1.5.1 上继续；`add_repo` + `git push origin HEAD:main` 成功（main efe87b9 → 8af9230，34 个提交，先做了隐私扫描：作者都是 noreply、无密钥）；读用户传来的 v2.0 验收结果（72 次真网关运行）| 判不了：pinew 那批碰上网关抖动 |
| 2026-12-04 | 主力工程师 session（云端会话） | **v1.5.2**：`acceptance-summary.py`（几何平均比 + 自助区间 + 缓存健康 + 判定）、`acceptance.py` 默认交替跑、`docs/ACCEPTANCE.md`、FACTS §N、证据数据入库；修 `check.py` 对环境变量的依赖；`update` 不再被未跟踪文件拦住；pi 1.7.0/1.8.0 升级演练 143/143；`check.py` 149 项 | v1.5.2 发版；等用户跑交替跑验收 |
| 2026-12-05 | 主力工程师 session（云端会话） | 用户跑完交替跑并上传结果（12-04）：读出来**没有一项变差，只剩耗时判不了**（FACTS N12–N18，证据入库）；**v1.5.3**：`acceptance.py --flip`、`acceptance-summary.py` 合并多轮 + 本地开销 + 稳健性、ACCEPTANCE.md 把“第二轮之后怎么收尾”在看新数据之前写死；`check.py` 154 项；发版后（非发版提交）又修了回归闸自己的一个偶发红：undo 的“超时不挡 agent”检查原来用 1 毫秒上限 + 真 git，CPU 一忙 git 比计时器先结束就不报警，加压 11 次红 3 次；改成“永远睡 20 秒的假 git + 150 毫秒上限”，同样加压 14 次全绿；`check.py` 末尾重复列出红项（之前红线被我 `tail` 截掉了，第一次整套回归那次红没抓到是哪项） | v1.5.3 发版；用户已拿到第二轮那条命令（`--tag acc3 --flip`），等他上传 `.txt` |
| 2026-12-06 | 主力工程师 session（云端会话） | 读完第二轮（12-05，先后调换，`.txt` + `.tgz`）：单读“不通过（prompt）”，与 12-04 合并（补充一）**偏差 → 二分**；偏差全在 p05（pinew 三次想个不停被 budget-guard 切断，仍通过；12-04 普通 pi 一次超时失败），因果没证明；证据入库（`docs/evidence/acceptance-20261205-flipped/`）、FACTS N19–N26（全部数字对原始数据重核过，改掉了记错的几处）、ACCEPTANCE §4c + **补充二**（二分缩成 p05 定向复测，规则和误报漏报先写死）；**v1.5.4**：`acceptance.py --tasks/--pairs`（逐次交替、数“想个不停”、按规则提前停，脚本化演练 + `rule_odds` 复算）、`acceptance-summary.py` 不再把被切断的最后一个请求读成缓存悬崖（合并悬崖运行 4 → 1）；HANDOFF 坑 26–27 | v1.5.4 发版；等用户跑 p05 复测并上传 `.txt` |
| 2026-12-06 | 主力工程师 session（云端会话） | 用户那边复测跑到 17 个运行时报“出了些意外没有跑完”，我写了“不可能确认就停”（看过 17 个运行后写的，真跑时没用上）并在沙箱里对 10,914 种状态逐个对照；之后用户一口气跑满了 32 个运行并上传 `.txt`（普通 pi 11/16、pinew 6/16）| 读完数据，还没发版 |
| 2026-12-07 | 主力工程师 session（云端会话） | 读完复测：规则判“没确认”（D = −5），在存档行上用 `acceptance.py` 自己的函数重算过；查出**对照臂不正常**（16 对全是 pinew 解码更快，普通 pi 11/16 超时，N29–N30）和**pinew 首请求 +66 token 而覆盖层哈希管不到**（N31）；证据入库、FACTS N27–N32、ACCEPTANCE §4d + 补充二（续）+ 补充三（前提检查，只对以后生效）+ §5 结案段、HANDOFF 坑 28–30、ROADMAP/README 同步；`acceptance-summary.py` 加“decode speed per arm”块；`acceptance.py` 的 `--dry-run` 改成实测时间花费；`check.py` 164 → 170 项；**v2.0.0**（通过，带说明；负载一字没动）| v2.0.0 发版；下一步 v2.0.x 工具补丁（负载指纹），然后叫用户升 pi 跑 `acc4` |
| 2026-12-08 | 主力工程师 session（云端会话） | **v2.0.1 验收工具补丁**（`tools/`、`bench/`、`docs/`；进模型请求的东西一字没动）：每个 pinew 运行存**负载指纹**（四个文件夹的内容哈希，与路径无关，`--payload-dir`；一个标签只装一种负载，续跑时指纹变了就拒绝）、每个运行存系统提示分段字符数和第一条用户消息长度、汇总工具新增“what ran”块（指纹/分段/首请求不一致时 WARNING）、**探针** `acceptance.py --probe`（补充三的前提检查：两臂交替发同一个长输出请求，量解码速度，约 $0.02）、免费自检标记绑定评测台代码、`arena-candidate.py --fingerprint`；评测台自检 406 项、`check.py` 170 → 193 项；FACTS N33（首请求大小在别的任务上也自己跳 13–16 token，数字对存档行重算过，改掉了我记错的任务名）、N34（指纹的定义与当前值）| v2.0.1 发版；pi 1.8.0 上的升级前演练全绿（N35）；用户拉了 v2.0.1 并把 pi 升到 1.8.0；**升级当天查出探针会把 1.8.0 的数字标成 setup 记的 1.5.0**（HANDOFF 坑 31），修好发 **v2.0.2**（探针当场问 `pi --version`、行里存 `pi_version`、验收脚本发现版本变了就重做 setup）；等他拉 v2.0.2，然后探针和 `acc4` |
| 2026-12-09 | 主力工程师 session（云端会话） | 用户拉了 v2.0.2 并跑了探针（pi 1.8.0，真网关）：**OK**，普通 pi 384 / pinew 381 token/秒（差 1.01 倍）；验收脚本按新逻辑自动重做了 setup、表头版本对（FACTS N36，证据 `docs/evidence/probe-20261209-pi180/`）；两臂首请求差 321 token，与 12-04/12-05 一样 | 叫用户开长轮 `acceptance.py --tag acc4`；等结果 |
| 2026-12-09（傍晚） | 主力工程师 session（云端会话） | 读完 acc4（用户 09:41 上传 `.txt`，pi 1.8.0、真网关、48 个运行）：**没有一项变差**，通过 23/24 对 23/24，总输入 1.04（0.84–1.31）差 0.01 判不了，按 §3 字面是“再看看”，我定了不加轮（§4e 第 3 条，写明是看过数据后定的）；查出 pinew p02 r2 是**停住 816 秒**不是想个不停（N38，事件流没留）；对着五轮存档行发现首请求 +67 token 的台阶 20/20 落在逐 token 缓存读上、这种形状多半解码更快（N39，**只是假设**：网关里两种后端、可能按前缀选）；证据入库 `docs/evidence/acceptance-20261209-pi180-acc4/`、FACTS N37–N39（对存档行重算过，改掉了我先写错的两处：p04 的轮数）、ACCEPTANCE §4e + §5 + §6、ROADMAP/STATE 同步；**没有发版**（只动了文档和证据）| 复验结案；下一步 v2.0.3 工具补丁（超时 / 停住的运行留最后几个事件） |
| 2026-12-10 | 主力工程师 session（云端会话） | **v2.0.3 验收工具补丁**（`tools/`、`bench/`、`docs/`；进模型请求的东西一字没动）：行里记 `timeout_s`、`wall_mono_s`、`last_event_s` 和 `stall`（停住 / 超时的运行最后几个事件、没结束的工具调用；路径抹成 `~`、密钥盖掉），汇总多“stalls”块和首请求缓存形状行（只读，不改判决）；同时更正了 N24 / N28 / N38 里“保真闸”的说法（pinew 没装保真闸，它在 `experimental/`）；自检 407 → 419、`check.py` 195 → 212 | `Release v2.0.3`；用户那边不用动，下次开长轮时拉 |
| 2026-12-11 | 主力工程师 session（云端会话） | 发完 v2.0.3 后三件不依赖用户的事（**没有发版**，只动 `tools/`、`docs/`）：(1) 离线重算五轮存档里的 p05“想个不停”——两臂比例差不多（pinew 10/28、普通 pi 12/31，方向随轮次翻转），没有 pinew 特有的信号（也没排除），v2.1 暂不做（N40，`check.py` 钉了计数）；(2) pi 1.9.0 沙箱演练全绿、黄金指纹不变（N41）；(3) pi 1.9.1（12-10 发布）演练：功能全过，pi 系统提示多了一小节 `<model>`（每次请求约 +30 token，两臂一样），黄金指纹变（N42）；演练脚本第一次把它判成“不能升”是误判（delegate 默认关那项同时比对了黄金指纹），已拆开、分拣逻辑拆成函数并加 3 项测试；`check.py` 212 → 220 项，评测台自检在 pi 1.5.0 / 1.8.0 / 1.9.0 / 1.9.1 上都是 419/419 | 用户那边不用动，pi 1.9.1 也不必升；下一步见“下一步”3–6 |
| 2026-12-11（下午） | 主力工程师 session（云端会话） | **edit-fidelity 复核**（只动 `tools/`、`experimental/`、`docs/`，没发版）：(1) 用已存的 248 个真网关运行离线量出 MiniMax-M3.1-Flash 上 edit 拒绝率约 3.7%/次（两臂一样，看不出对通过率的影响，N43）；(2) 新脚本 `tools/pi-roundtrip.mjs` 用 pi 自带的 edit / write 工具在 pi 1.5.0 / 1.8.0 / 1.9.1 上实测：混合换行只在 ≤ 1.5.0 被改写（1.5.1 修了），Latin-1 与 write 覆盖 CRLF 两条还在（N44）；(3) 实验文件 `edit-fidelity.ts` 改成默认不拦混合换行（旧版会在 pi 1.8.0 上误拦安全的 edit），仍不装；`check.py` 220 → 225 项（N43 计数钉 3、实验文件逻辑 2） | 用户那边不用动；下一步：压缩/交接前的会话长度统计（要他跑一条只读命令，写好再说）、MCP 暴露方式表 |
