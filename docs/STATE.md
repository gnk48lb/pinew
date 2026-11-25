# STATE — 上一个工作段停在哪

**每个工作段结束前更新这一页**（它是下一个 session 接上的唯一入口）。只写现状和下一步，历史看 `git log` 和 `CHANGELOG.md`。

- 最后更新：2026-11-25 · 更新者：主力工程师 session（附件模式）
- 当前版本：**v1.1.0**（发版提交 `Release v1.1.0`；`package.json` 1.1.0；CHANGELOG 有条目）。基线 v1.0.0 = `8e9114f`，哈希在 `docs/baseline/v1-SHA256SUMS.txt`（有意改动登记在 `docs/baseline/intentional-changes.txt`）。
- **会话环境**：用户是免费账号，没有云端会话，**附件模式**（HANDOFF §8）：仓库来自用户传的 tar.gz；GitHub 的 `main` 停在 `efe87b9`，附件模式推不了。每个工作段结束，把整个仓库（含 `.git`）打成 `pinew-YYYYMMDD-<提交号>.tar.gz` 交给用户，他下载保存，下次新对话传回最新的。沙箱能联网装包（`npm view` 返回 1.6.0；用户的 pi 是 1.5.0，**别升**）。
- 用户 WSL 上 pinew 的状态：**还没装**（`~/pinew` 不存在，`~/.pi/agent` 里很可能是 `install_v1.py` 复制的 v1）。真实情况等 `collect-state.py` + `pinew.py install --dry-run` 的输出。

> **推进规则（用户 11-23 定、11-25 重申）**：没有“先用一两周、攒摩擦再做”的门槛；按 `ROADMAP.md` 的顺序 v1.1 → v1.2 → … → v2.0 → v3+ **连续推进**；他报摩擦就记 `FRICTION.md` 并插队；验收用可测标准；只有“要他拍板的事”或“要他在 WSL 里跑一条命令才能继续的验证”才停下来等；结束这一轮之前先把不依赖他的活做完。

## 已验证（沙箱：pi 1.5.0 + `dev/mock_gw.py`，2026-11-25；mock 不是真网关）

- `python3 tools/check.py` 56 项全绿，约 22 秒：包加载（`doctor`）、`--preset explore/deep` 在 agent 目录没有 `presets.json` 时也生效、安全带拦 `rm -rf old`、3 次请求的会话前缀严格只追加、system+tools 指纹与“复制式 v1”**逐字节相同（前缀 +0）**、基线/密钥/邮箱卫生、安装器场景（全新 / 复制式 v1 / 改过的 v1 / 用户自己的文件 / **kill -9 打断在 13 个步骤的每一处** / 仓库有新版 AGENTS.md / `update --from` 归档与 `auto` / git 的发版标记更新与退回 / 拒绝场景 / status）。`undo` 后 agent 目录与安装前**逐字节一致**。
- `tools/smoke.py` 在 mock 上跑通（真网关数字要用户跑）。

## 没验证（别当成已知没问题）

- **任何东西在用户的真 WSL 上装 pinew 的行为（一次都没装过）**：特别是 ①WSL 里找 Windows 的 Downloads（`cmd.exe /c echo %USERPROFILE%` + `wslpath`，沙箱不是 WSL，没法测；有 `/mnt/c/Users/*/Downloads` 和 `~/Downloads` 两层回退）②用户真实的 `settings.json`（可能有别的 `packages`、对象形式的条目）③托管安装的 `pi list`/RPC 输出。
- 真网关上首请求前缀 token 数：用 `tools/smoke.py record before` / `record after` / `compare`（用户跑，约 $0.001）。
- `git:` 方式安装在用户 WSL 上；`agent_before_settle` 钩子（v1.4）；官方 `plan-mode/` 的 `context` 钩子对缓存的影响（v1.4）；`grep/find/ls` 的前缀代价（v1.2，要真网关）；`edit-fidelity.ts` 在 1.5.0 上。

## 下一步（按顺序；做完一版就开下一版）

1. **用户真机：装 v1.1.0**（一条命令，见“等用户的”）。他贴回 collect-state + dry-run 输出后，我按真实情况核对计划，再给“正式安装 + 烟测”的一条命令。
2. **v1.2.0 开局多档位**（不依赖他的部分先做）：修 `--preset` 盖掉 `--thinking`（`check.py` 里把 `THINKING_CLI_WINS` 翻成 True）、预设的 `tools` 不再关掉 MCP 入口、档位 quick/explore/deep/review（+每档一行用途说明）、`tools/measure-tiers.py`（真网关量前缀）。
3. v1.3.0 撤得回 + 每轮花费；v1.4.0 计划/待办/验证闭环；v1.5.0 子代理（默认关）；v2.0 验收。

## 等用户的

- 先把本次交付的 `pinew-*.tar.gz` 下载到 Windows 的 Downloads，再在 WSL 里跑我给的**一条**命令（collect-state + `install --dry-run` + 烟测“before”，只读，约 $0.001）。
- 每个工作段结束：下载 `pinew-*.tar.gz` 并保存；开新对话时把最新的传回来。

## 开放问题（只有用户能答；一次一个，二选一；他没回就先做不依赖答案的部分）

- 要不要在 `~/.local/bin/` 放几个启动脚本（`pq`/`pe`/`pd`/`pr`），还是自己写 alias？→ v1.2.0（我倾向启动脚本：`undo` 能删，不用他改 shell 配置）。
- 他日常主要拿 pi 做什么？（改自己的项目 / 写脚本运维 / 读别人的代码 / 混合）→ 微调档位的指令，不阻塞。
- `pi --list-models` 里有没有更便宜或更强的备选模型？→ 档位要不要带 `model`（默认不带）。
- （可选）旧仓库 `gnk48lb/pi` 归档；GitHub 上的 `auto-tag.yml`。都不影响功能。

## 工作段日志

| 日期 | 谁 | 做了什么 | 停在哪 |
|---|---|---|---|
| 2026-11-22/23 | 教学 session（交接） | 搭 `pinew`：包外壳 + 基线 + 实验室脚本 + 评测台 v0.3 + 模拟网关 + 证据；写 HANDOFF / FACTS / ROADMAP / STATE / OLD-REPO-MAP；沙箱验证包加载、安全带、预设；发现并记录双装崩溃与 `--preset` 静默无效 | v1.0.0；v1.1 一行没写 |
| 2026-11-23/24 | 教学 session（按用户反馈修订） | **去掉“先用一两周再攒摩擦”的门槛**（推进规则，ROADMAP/HANDOFF/OPENING_PROMPT/STATE 统一）；p16 口径统一成“按规格实现、测试不动、如实报告”；新记 `--preset` 盖 `--thinking`（G7）、`compat` 照样生效（F9，更正了 HANDOFF §5.9）、`agent_before_settle`（F8）；FACTS 的 suite1/think-low 标签按日期改准、I4 补逐句累计；跨账号说明；ROADMAP：v1.1 非包文件同步约定、v1.2 不单列 `plan` 档并评估 `grep/find/ls`、v1.3 检查点改按用户消息 + 每轮花费一行、v1.4 采用 `plan-mode` 并以 `agent_before_settle` 做验证闭环；`collect-state.py` 补打模型级 `compat`；`seed-check.sh` 加 G7 检查 | v1.0.0；v1.1 一行没写 |
| 2026-11-24 | 教学 session（推送） | 用户装好 Claude GitHub App 后，`main` 推上 `gnk48lb/pinew`（`git ls-remote` 核对过）；推 tag `v1.0.0` 被 403（`POST git-receive-pack`，同一接口推分支是 200；连试 4 次一样），后来查到官方文档写明这是云端会话 GitHub 代理的有意限制（FACTS F11），没绕——记进 HANDOFF §5.17；发版标记改成“`Release vX.Y.Z` 提交 + 版本号 + CHANGELOG”（ROADMAP 规则 6、v1.1 “版本怎么认”）；实测 `pi install git:…` 的提交号/`@main`/不带 ref 三种写法（FACTS F10）；备好可选的 `tools/github/auto-tag.yml`（用户在网页上粘一次才生效）；新账号的第一个会话是普通聊天（没有 `add_repo`，只能要附件）→ `OPENING_PROMPT.md` 重写成“云端会话 claude.ai/code 选仓库”，`.claude/CLAUDE.md` 加了常驻规则 | `main` 在 GitHub 上；远端没有 tag；v1.1 一行没写 |
| 2026-11-24 | 教学 session（改附件模式） | 用户新账号是免费版（云端会话不可用：官方文档 + Engadget）→ OPENING_PROMPT 改成“新开普通对话 + 传附件 + 粘开场消息”，HANDOFF §8 加附件模式，ROADMAP v1.1 加 `update --from <tar.gz>` 与 Downloads 路径，FACTS F12；重新打包 `pinew.tar.gz`/`pinew.zip` | 等用户在新账号开第一个会话；v1.1 一行没写 |
| 2026-11-25 | 主力工程师 session（附件模式） | **v1.1.0**：`tools/pinew.py`（status/install/update/undo/doctor；迁移复制式 v1、登记包、放 AGENTS.md、合并设置；journal+原子写+读回；undo 逐字节还原）、`tools/check.py`（56 项回归闸）、`tools/smoke.py`、`tools/golden/`、`preset.ts` 读包内 presets（FACTS F13–F16）；文档 CHANGELOG/README/ROADMAP/HANDOFF/FACTS 同步 | v1.1.0 发版；等用户在 WSL 上跑第一条命令 |
