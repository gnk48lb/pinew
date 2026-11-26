# STATE — 上一个工作段停在哪

**每个工作段结束前更新这一页**（它是下一个 session 接上的唯一入口）。只写现状和下一步，历史看 `git log` 和 `CHANGELOG.md`。

- 最后更新：2026-11-26 · 更新者：主力工程师 session（附件模式）
- 当前版本：**v1.3.1**（发版提交 `Release v1.3.1`；`package.json` 1.3.1；CHANGELOG 有条目）。基线 v1.0.0 = `8e9114f`，哈希在 `docs/baseline/v1-SHA256SUMS.txt`（有意改动登记在 `docs/baseline/intentional-changes.txt`）。
- **会话环境**：用户是免费账号，没有云端会话，**附件模式**（HANDOFF §8）：仓库来自用户传的 tar.gz；GitHub 的 `main` 停在 `efe87b9`，附件模式推不了。每个工作段结束，把整个仓库（含 `.git`）打成 `pinew-YYYYMMDD-<提交号>.tar.gz` 交给用户，他下载保存，下次新对话传回最新的。沙箱能联网装包（`npm view` 返回 1.6.0；用户的 pi 是 1.5.0，**别升**）。沙箱里的 pi：`~/rt`（`npm i @earendil-works/pi-coding-agent@1.5.0`），`. dev/env.sh` 后 `python3 tools/check.py`。
- 用户 WSL 上 pinew 的状态：11-26 第一次体检已回（FACTS M）：`~/pinew` 已解开（544ec33），`install --dry-run` 的计划与真实状态吻合（12 个 v1 文件逐字节一致 → 移走 11 个、AGENTS.md 认领、登记 `../../pinew`），烟测 before = **1,902 token / $0.00029**（FACTS C 末行）。**还没正式安装**。他的归档在 `/mnt/d/code/VisualStudioCode/AI/pi/pinew/`，不在 Downloads。

> **推进规则（用户 11-23 定、11-25 重申）**：没有“先用一两周、攒摩擦再做”的门槛；按 `ROADMAP.md` 的顺序 v1.1 → v1.2 → … → v2.0 → v3+ **连续推进**；他报摩擦就记 `FRICTION.md` 并插队；验收用可测标准；只有“要他拍板的事”或“要他在 WSL 里跑一条命令才能继续的验证”才停下来等；结束这一轮之前先把不依赖他的活做完。

## 本轮做完的（各有 `Release vX.Y.Z` 提交，说明在 CHANGELOG）

- **v1.1.0 机制**：`tools/pinew.py`（status / install [--dry-run] / update [--from auto|文件|目录] [--to] / undo / doctor）、`tools/check.py`（回归闸）、`tools/smoke.py`（真机首请求前后对比）、`tools/golden/`；`preset.ts` 读包内 `config/presets.json`。前缀 +0。
- **v1.2.0 开局多档位**：quick/explore/deep/review 四档（每档一行说明）、`--thinking` 以命令行为准、中途 `/preset` 不再关 MCP、`install --launchers` 写 `pq/pe/pd/prv`（可选，undo 能删）、`tools/measure-tiers.py`。无预设时前缀 +0；带档位时 quick +84、review +179（mock 估算）。
- **v1.3.1 真机体检后的补丁**：`update --from auto` 记住归档文件夹（`--inbox`）、`undo` 在 `/mnt/` 下时限放宽并提示慢、`smoke.py` 不再把失败请求当成 0 token。
- **v1.3.0 撤得回 + 每轮花费**：`undo.ts`（`/undo`、`/undo redo|list|force`，git 检查点在 `refs/pinew/cp/`）、`cost-line.ts`（状态栏每轮一行 + `/cost`）。前缀 +0。

## 已验证（沙箱：pi 1.5.0 + `dev/mock_gw.py`，2026-11-26；mock 不是真网关）

- `python3 tools/check.py` **97 项全绿，约 55 秒**：包加载（`doctor`：命令都来自包）、四档的工具/指令/思考预算、`--thinking` 优先级六种组合、MCP 经 `/preset` 不丢、安全带拦 `rm -rf old`、3 次请求的会话前缀严格只追加、system+tools 指纹与复制式 v1 **逐字节相同**、基线/密钥/邮箱卫生、安装器场景（全新 / 复制式 v1 / 改过的 v1 / 用户自己的文件 / **kill -9 打断在每一步** / 仓库有新版 AGENTS.md / `update --from` 归档与 `auto` / git 的发版标记更新与退回 / 拒绝场景 / 启动脚本 / status）、`/undo` 18 项（含 HEAD 守卫、非 git、超时、未跟踪文件上限、3 万文件仓库）、每轮花费 4 项（`/cost` 与 pi 的 `get_session_stats` 对得上）、烟测 2 项（含“网关挂了必须报失败、不能记成 0 token”——第一条命令演练时抓到的）。`undo` 后目录与安装前逐字节一致。
- 3 万文件仓库上：一次检查点约 0.06 s，整个 `/undo` 约 0.7 s（沙箱本地盘）。

## 已验证（真机，2026-11-26，用户的 WSL2）

- `collect-state.py`、`pinew.py status`、`install --dry-run`、`smoke.py record before`、`pi --list-models` 在他的机器上都跑通（pi 1.5.0 托管安装，路径 `~/.local/bin/pi`）。dry-run 的计划完全对得上真实状态。

## 没验证（别当成已知没问题）

- **正式安装在他机器上的行为**（`install` 真写、`doctor`、`undo`）；`update --from`（含 `--inbox` 记忆）在真机上没跑过；WSL 里用 `cmd.exe`+`wslpath` 找 Downloads 也没验证到（他的归档不在 Downloads）。
- **真网关数字**：烟测 after/compare（前缀前后相等）、`measure-tiers.py`（各档真实前缀、grep/find/ls 的真实代价）。
- `/undo` 在他真实项目里的行为：他的项目大概率在 `/mnt/d/...`（慢，v1.3.1 放宽到 10 s 并会提示实测耗时）；git 版本；换行转换（混合换行可能不是逐字节还原）；`--continue` 之后 `/undo`（`session_start` 重放，没测）。
- TUI 上的样子：`/preset` 列表里的说明、状态栏那一行的宽度。
- v1.4 起一律没做。

## 下一步（按顺序）

1. **用户真机：正式安装**（一条命令：install → doctor（不过就自动 undo）→ 烟测 after/compare → `measure-tiers.py`；约 $0.003、1 分钟）。
2. 他贴回输出后：核对前缀是否相等、各档真实前缀 → 让他在自己的 git 项目里开 pi 改个东西、`/undo` 一次、看状态栏；同时用 `update --from <明确路径> --inbox /mnt/d/code/VisualStudioCode/AI/pi/pinew` 升到 v1.3.1（顺便第一次真机验证 `update`）。
3. **v1.4.0**（不依赖他）：先读官方 `plan-mode/`（`index.ts`+`utils.ts`）再采用，删 `prompts/plan.md`；`todo.ts`（+42~95 token，只在需要的档位）；验证闭环（`agent_before_settle`，默认关，≤2 轮）；AGENTS.md 加“规格与测试矛盾”一行（真网关量 token；效果在 MiniMax 上没测）。
4. v1.5.0 子代理（默认关）→ v2.0 验收（含 `tools/upgrade-drill.py`、bench 子集，要真网关约 3 小时）→ v3+（ROADMAP 表）。

## 等用户的

- 在 WSL 里粘贴“正式安装”那一条命令，整段输出贴回（同时写进 `~/pinew-install-run.txt`）。改动：`~/.pi/agent` 里 11 个旧复制文件移进 `.pinew/tx/<时间>/files/` 备份、`settings.json` 加一条 `packages`、新建 `.pinew/` 记账；体检不过会自动撤销。
- 每个工作段结束：下载 `pinew-*.tar.gz` 存到 `D:\code\VisualStudioCode\AI\pi\pinew\`；开新对话时把最新的传回来。

## 开放问题（只有用户能答；一次一个，二选一；他没回就先做不依赖答案的部分）

- 要不要用启动脚本 `pq/pe/pd/prv`（装在 `~/.local/bin`，`undo` 能删，需要 `install --launchers`），还是自己写 alias？（我倾向启动脚本）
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
