# pinew

A measured, cache-friendly customization pack for [pi](https://pi.dev) (the terminal coding agent), being iterated from the measured "v1" into a daily-driver coding agent. It is a pi package: extensions, skills, prompt templates, plus config files that an installer places into `~/.pi/agent/`.

pinew 是给 pi（pi.dev 终端 coding agent）做的定制包：在用户自己的 WSL、网关和模型上**实测**过每样东西占多少前缀、怎么断缓存、花多少钱（`docs/FACTS.md`），再一版版往“日常主力”迭代（`docs/ROADMAP.md`）。

## 状态

- 当前版本 **v2.1.11**（子代理在你的真网关上的第一次实测结果记下来了：判 PARTIAL——助手能用（8 次运行 0 失败、费用算进合计、答案 9/9 对没编造，每句追问只要自己读的 0.17 倍，主对话少背约 17k token），但第一问要约 7.6 句追问才回本（线 7），问到助手没带回的细节时 5/6 次又派了一次助手、整个 5 句会话花了自己读的 2.75 倍；所以**默认仍然关着**，手册写了什么时候值得开（`docs/USAGE.md` §5、FACTS I13）。检查工具里的“估算”换成了实测（$0.0529、192 秒）。只有文档、工具文字和测试，模型读到的东西一字没变，前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.10**（`tools/delegate-check.py` 补了两处判定：自己读日志的那一组本身就答错时，不再硬判 PASS（改判 INCONCLUSIVE：看不出助手有没有拖后腿）；助手那一组第一问没答对（而自己读是答对的）也会计入。起因：我在假环境里重演你要跑的命令时，用了对不上日志的脚本化模型，两组全答错，旧版却照样判 PASS。只有工具、文档和测试，模型读到的东西一字没变，前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.9**（新增 `tools/delegate-check.py`：在你自己的模型和网关上量一次“子代理值不值”（同一份大日志，自己读 vs 交给助手读，交替各 3 轮，看助手有没有真跑、花费算没算进去、没带回的细节它是去读还是编造）；跑一次估算约 3–5 美分、3–6 分钟（还没在真网关上量过）。顺带写明：pi 的 `--tools` 白名单会把 delegate 一起挡掉。只有工具、文档和测试，模型读到的东西一字没变，前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.8**（我把第 2、3 课按“第一次做的人”预演了一遍，改了会让走开用法白跑的坑：任务 / 汇报 / 日志改放到项目外面的 `~/pinew-runs/`——写在项目里的话，之后 `/undo` 会把 `report.md` / `run.log` 清空（沙箱里复现过）；第 3 课第一步补上 `preflight.py --cmd … --write`（原来没有哪一步生成 `.pi/verify.json`，不写的话整个任务会在“没验证”的状态下跑完）；第 2 课补了“`git status` 不干净先怎么办”。只有文档和测试，模型读到的东西一字没变，前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.7**（你做第 1 课时暴露的几处小毛病：`update` 遇到“克隆被改过”（比如在 `~/pinew` 里开了能写文件的普通 `pi`、让它改了东西）时，不再只说一句英文“commit or stash”，而是列出被改的文件、给中文结论、再给一行可以直接粘贴的还原命令（仍然不会自动丢弃任何东西）；第 1 课课文改了三处：`Ctrl+O` 管的是工具输出、先复制再 `/new`（它会清屏）、用底栏的 `preset:explore` 分辨只读的 `pe` 和普通 `pi`。pi 1.10.0 在沙箱里验过：功能检查全过，只有和 1.9.1 同值的“黄金指纹”红（pi 自己多了 `<model>` 小节，约 +30 token/请求），herdr 探针也过，你先留在 1.8.0 就行（FACTS N62）。只有文档和工具，模型读到的东西一字没变，默认请求前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.6**（收尾课 `docs/LESSON.md`：5 课，照着做——只读提问 → 一次小改动（先试检查命令、再改、再 `/undo`）→ 走开一次 → 插话 / 计划 / 预算 → 同一件小事在 Claude Code 和 pi 里各做一次来比；补了 `/verify run`（手动跑一次检查命令）的测试；`live-check.py` 的 `unattended` 写上了你 12-18 的实测数字（7 次请求、26 秒、$0.0019，模型没被“先给计划、等确认”卡住）；herdr 探针 `dev/herdr_e2e.py` 入库（pi 1.5.0 / 1.8.0 / 1.9.1 各 6/6）。只有文档和工具，模型读到的东西一字没变，默认请求前缀 +0，负载指纹仍是 `394d1014c31d`。上一版 **v2.1.5**（第一个真任务的工具箱 + herdr 桥接：新增 `tools/preflight.py`——在一个新项目里开第一个任务之前先跑它（不花 token、不连模型）：看项目放在哪（/mnt 下的 Windows 盘会很慢）、pi 会读到哪些 `AGENTS.md` / `CLAUDE.md`、里面有没有“先给计划、等我确认”这类无人值守时没人能答的规则，再把项目自己的检查命令在没动过的树上跑一遍，看它本来就能不能通过、要多久；`--write` 才会写 `.pi/verify.json`。`/verify` 的检查命令起不来（exit 126 / 127：工具没装）时不再把它当成代码问题交给模型、白花两轮，而是直接告诉你“验证没跑起来”；检查很慢时会显示已经跑了多久。`live-check.py` 多一个场景 `unattended`（项目规则要求等确认、`-p` 下没人能答：模型是停在计划上，还是直接干活；没在真网关上跑过）。pinew 自己的菜单（安全带的允许 / 拒绝等）在 herdr 窗格里现在会显示成“需要你输入”——前提是你自己运行 `herdr integration install pi`（它只加一个文件，`uninstall` 能删）；不用 herdr 时什么都不变，herdr 默认也不会给 pi 加东西。方向：pinew 保持通用，不为单个项目特化。进模型请求的东西一字没动，默认请求前缀 +0，负载指纹 `394d1014c31d`。上一版 v2.1.4（真网关第一次实测 + 两处小修：他 12-15 晚在真网关上连跑 4 次 `live-check`（pi 1.8.0 · MiniMax-M3.1-Flash）：验证闭环 4/4、插话 4/4 通过，计划模式 2 次通过、2 次模型漏标最后一步的 `[DONE:n]`（进度停在 3/4）；每次完整运行 16–18 次请求、约 $0.003、不到一分钟，比之前估的低一个量级。修了两处：计划模式漏标时提醒模型一次，仍没标就关掉进度跟踪并提示（以前会一直停在旧进度，还往之后每条消息里塞“剩余步骤”）；验证闭环把失败输出交回去时多说一句“收尾报告要覆盖原任务改过的所有文件”（4 次里收尾报告都只提了最后那处修复）。默认请求前缀 +0，负载指纹 `556316f13eb6`。上一版 v2.1.3（真网关行为检查 + 计划模式一处修复：新增 `tools/live-check.py`，在你的真网关上、用你的模型，把计划模式、插话、验证闭环各跑一次，每项出 PASS / PARTIAL / FAIL（几美分、几分钟；先加 `--dry-run` 看它要做什么，不发任何请求）；沙箱里第一次试跑时发现：计划模式里选“执行”后，扩展多发一条“Plan Steps”消息、让模型白回一轮（pi 1.5.0 / 1.8.0 / 1.9.1 都是 7 次请求），现在去掉，6 次；进模型请求的系统提示和工具一字没动，前缀 +0，负载指纹 `9f6ca8e46d05`。上一版 v2.1.2（无人值守用法：`pi -p` 没有界面，pi 的提示函数在那里什么都不做，所以以前 `/verify` 验证通过了、还是“两轮都没修好、放弃了”，终端里看不出来，只剩模型自己写的“完成了”；现在每件事在终端（stderr）写一行：`[verify] on / failed 1/2 / passed / STILL FAILING / NOT RUN`，收尾一行 `[cost] 请求数, 用时, 缓存命中, 输入, 输出, 花费`；手册新增一节“不盯着：给一个提示，回来读结果”（`PINEW_VERIFY_TRUST=1 pd --verify -p "…"`，跑完 `pi -c` 再 `/undo` 能撤回，沙箱测过）；顺带两处修复：`/verify` 在原生 Windows 上改用 pi 自己的 Git Bash，安装器拒收压缩包时不再留空临时文件夹；`check.py --release` 在发版前核对负载指纹。进模型请求的东西一字没动，前缀 +0，负载指纹 `4c7014099ed8`。上一版 v2.1.1（只动工具：新增 `tools/compact-check.py`，在你的真网关上真跑一次，检查“任务中途自动压缩、压完接着做完、早先的内容没丢”，通过了再决定开不开 `compact-at`；`pinew.py status` 在“安装记录比仓库旧”时多一句解释；进模型请求的东西一字没动，前缀 +0，负载指纹仍是 `7fe22fa09b8b`（此前文档里写的 `86f2a88a2e4d` 是抄错的，v2.1.2 更正）。再上一版 v2.1.0 长任务档：预算护栏分两档——`quick` 预设仍是紧限，其余默认放宽到 150 次调用才提醒“看看进度”、400 次才停，`/budget` 查看和切换；`pinew.py compact-at 350k` 让 pi 在上下文过 350k 时自动压缩一次（opt-in、可撤销、按模型设）；新的使用手册 **`docs/USAGE.md`**；`tools/cc-stats.py` 只读统计 Claude Code 会话。进模型请求的东西：前缀 +0 token/请求，负载指纹 `7fe22fa09b8b`。**怎么用先看 `docs/USAGE.md`。** 上一版 v2.0.3：验收工具补丁：停住或超时的运行在行里留下“停在哪”，汇总多一块 stalls 和首请求缓存形状，只动工具，进模型请求的东西一字没动；v2.0.2：修探针和验收脚本在 pi 升级后把数字标成旧版本的毛病，只动工具；v2.0.1：验收工具补丁：每个 pinew 运行存**负载指纹**和系统提示分段，汇总工具多一块“what ran”，新增探针 `acceptance.py --probe`（开长轮前先查两臂此刻解码速度是否一样，约 $0.02）；进模型请求的东西一字没动；v2.0.0：v2.0 验收结案：**通过，带说明**；进模型请求的东西与 v1.5.1 逐字相同，只动了工具和文档；v1.5.4：验收工具：`acceptance.py --pairs` 的 p05 定向复测、汇总工具不再把被切断的请求读成缓存悬崖；v1.5.3：验收打分脚本能合并多轮、多打印本地开销和稳健性；v1.5.2：验收打分脚本 + 交替跑；v1.5.1：验收脚本 `acceptance.py`；v1.5.0：助手 delegate，默认关；v1.4.2：验证闭环 + 升级演练；v1.4.1：更新由新版自己的 pinew.py 来做；v1.4.0：计划模式 + AGENTS.md 一条规则；v1.3.1：安装机制 + 开局多档位 + `/undo` 和每轮花费）：在 v1.0.0（实测过的 v1，字节级原样，`docs/baseline/`）之上加了**安装/迁移/更新/退回/自检**（`tools/pinew.py`、`tools/check.py`、`tools/smoke.py`）。默认前缀比 v1.0.0 多 38 token/请求（v1.4.0 的 AGENTS.md 一条规则），开 `--delegate` 等才会再加。v2.0 验收做过四次（pi 1.5.0，真网关）：前两次“再看看”；第三次（先后调换，与第二次合并各 48 次）通过率没变差（45/48 对 42/48），五项指标的点估计在带宽之上，偏差全在 p05 一道题；第四次是 p05 的定向复测（16 对），按事先写死的规则判“没确认”（普通 pi 11/16、pinew 6/16 想个不停），但那个时段普通 pi 一臂不正常（解码慢 2.3 倍、11 次超时），所以这是弱证据，**不等于排除**。按预先写好的规则发 v2.0.0（“通过，带说明”）。**已知的软肋：p05 这类“要精确、含边界情况”的优化题上，pinew 约三成的运行会想个不停（9/25），被 budget-guard 封在约 8 万输出 token（约 $0.07、6–14 分钟）以内，25 次都通过测试。**日常手感与 v1.5.4 完全相同。详见 `docs/ACCEPTANCE.md`（§4d、§5）。下一步看 `docs/STATE.md`。

## 开局选档（v1.2.0）

```bash
pi --preset quick      # 日常小改动：low 思考、四件套、最小改动      （启动脚本 pq）
pi --preset explore    # 只读探索：read/grep/find/ls                 （pe）
pi --preset deep       # 难题：high 思考，先假设再验证               （pd）
pi --preset review     # 审查改动：只读，会跑 git diff/log           （prv）
```

档位在**开局**选；会话中途 `/preset` 会断一次缓存（5k 历史约 $0.0006）。`pinew.py install --launchers` 才会写 `pq/pe/pd/prv` 启动脚本（`undo` 能删）。`--thinking` 现在以命令行为准。

## 验收（v2.0）

`python3 ~/pinew/tools/acceptance.py --dry-run` 看计划；去掉 `--dry-run` 就跑：评测台开发题 8 道，每题“普通 pi ×3 → pinew ×3”交替跑（网关的快慢对两臂一视同仁），共 48 次，约 1–1.5 小时、约 $0.4，跑完终端会打印结论并给一个 `.txt` 结果文件；中断了再运行同一条命令就接着跑。怎么判、判定规则和前四次的结果见 `docs/ACCEPTANCE.md`。第二轮（两臂先后调换，和上一轮合并判）：`python3 ~/pinew/tools/acceptance.py --tag acc3 --flip`；p05 复测：`--tag rep1 --tasks p05 --pairs 16`（**实测 4 小时 38 分、$0.87**，不是 1 小时）。每次升级 pi 后用新的 `--tag`（下一次 `acc4`）复验一次。

## 助手（delegate，v1.5.0，默认关）

- `pi --delegate`（或会话里 `/delegate on`，会断一次缓存）：多一个 `delegate` 工具，主模型可以把“要读很多、只要结论”的活交给一个空上下文的助手（只读工具、同一个模型），**只有它的最终回答回来**。回答最多 6000 字符，超了会明说“已截断”；回答后面会列出助手读过的文件，主模型缺细节时直接去读，不要再派一次。助手的花费计入页脚；状态栏显示累计。每个会话最多 8 次、同时 3 个、每个 300 秒。
- 为什么默认关：它只在“要读很多（≈13k token 的日志）、之后追问很多（≥6 句）、回答很短”时才划算；开着时每个请求多约 125 token（mock 估算）。

## 验证闭环（v1.4.2，默认关）

- `pi --verify`，或会话里 `/verify <命令>`（例 `/verify npm test`）：模型改完文件、准备收工时自动跑这条命令；没过就把输出尾部交给它再修一次，**每条消息最多 2 轮**，还不过就停下来告诉你。没改文件的消息不验证；按 Esc 一定能停；命令带 `CI=1`、有超时（默认 300 秒）。
- `/verify on|off|run|save` 开/关/手动跑一次/把命令存进 `.pi/verify.json`。项目里 `.pi/verify.json` 的命令第一次会先问你（别人的仓库不能一启动 pi 就在你机器上跑命令）。

## 计划模式（v1.4.0）

- `pi --plan` 开局就是只读的计划模式（工具表从第一个请求起就是对的）；会话里 `/plan` 开/关，`/plan 要做的事` = 开计划模式并把这件事发出去。计划模式里写文件的工具关了，bash 只能跑只读命令（`find -delete`、`curl -o`、`sed -i`、重定向都会被拦）。它给出带编号的 `Plan:` 之后会问你：执行 / 留在计划模式 / 修改；`/todos` 看进度。
- 中途 `/plan` 开关会改工具表、断一次缓存；知道要先计划就用 `pi --plan` 开局。

## 撤销和花费（v1.3.0）

- `/undo`：把文件退回到你**上一条消息之前**的样子（改过的、删掉的、原本没跟踪的文件；之后新建的会被删）。`/undo redo` 反悔，`/undo list` 看检查点，`/undo force` 在 HEAD 变过之后硬撤。只管文件，不管提交/分支/暂存区；`.gitignore` 里的文件不碰；非 git 目录会明说“不可用”。
- 状态栏每轮一行：`本轮 $0.00041 · 命中 91% · 入 5.0k / 出 210 · 本条消息 3 轮 $0.00130`；`/cost` 打印它累计的数（和 pi 的 `/session` 对得上）。`PINEW_COST_LINE=off` 关掉。
- 项目放在 Windows 盘（`/mnt/c`、`/mnt/d` …）上 git 会慢好几倍：检查点的时限在那里放宽到 10 秒，慢于 2 秒会提示一次实测耗时；超时的那条消息就没有检查点（`/undo` 回不到它之前）。项目放在 WSL 自己的盘（`~/…`）上就没事。

## 安装 / 升级 / 退回 / 出问题怎么办

```bash
python3 ~/pinew/tools/pinew.py install --dry-run   # 先看计划（只读）
python3 ~/pinew/tools/pinew.py install             # 装好：清掉复制式 v1、登记包、放 AGENTS.md、合并设置（每步可退）
python3 ~/pinew/tools/pinew.py status              # 现在装了什么、和仓库差在哪（只读）；doctor 再验一遍 pi 真的加载了什么
python3 ~/pinew/tools/pinew.py update --dry-run   # 升级先看计划（只读）：从 GitHub 拉最新的 Release 提交；去掉 --dry-run 才真升；换文件夹的活由新版自己做
python3 ~/pinew/tools/pinew.py update             # 真升级。没网或拉不下来时：update --from auto --inbox <放 pinew-*.tar.gz 的文件夹>（归档模式）
python3 ~/pinew/tools/pinew.py undo                # 退回最近一次安装/同步；代码退回：update --from ~/pinew.prev-<时间> --allow-downgrade
```

pi 起不来：`pi -ne` 能进去（不加载扩展），然后跑 `doctor`；或直接 `pinew.py undo`。改过的 `AGENTS.md`/设置只会被提示，不会被覆盖。

## v1.0.0 里有什么

| 部件 | 位置 | 作用 | 占前缀 |
|---|---|---|---|
| 工作约定 | `config/AGENTS.md` | 8 条（先读后改、改完验证、不擅自 commit/push、两次失败就停…） | +285 token/请求 |
| 安全带 | `extensions/safety-gate.ts` | 拦危险 bash（`rm -r`、sudo、`git reset --hard`…）、写 `.git/` `.env`、读密钥文件 | 0 |
| 预算护栏 | `extensions/budget-guard.ts` | 一次运行输出 token / 调用次数 / 费用超限时提醒一次，再超则中止；v2.1.0 起分两档：`tight`（原数字，`quick` 预设用）和 `long`（默认，宽 5–7 倍）；`/budget` 查看 / 切换；数字写在 `config/budget.json`，可被 `~/.pi/agent/budget.json` 和项目 `.pi/budget.json` 覆盖 | 0 |
| 预设 | `extensions/preset.ts` + `config/presets.json` | `pi --preset explore`（只读）、`deep`（高思考） | 0 |
| 提示模板 | `prompts/` | `/init` `/review` `/commit` `/explain`（`/plan` 自 v1.4.0 起是计划模式扩展） | 0（用时 +40） |
| 隐藏技能 | `skills/` | `/skill:debug`、`/skill:refactor`（只能手动触发） | 0（用时 +97） |

前缀数字：MiniMax-M3.1-Flash，pi 1.5.0，用户网关（`docs/FACTS.md` §C）。

## 目录

```
docs/      HANDOFF（交接，先读）· STATE（停在哪）· ROADMAP（排期与验收）· FACTS（硬结论表）· USAGE（怎么用，查阅）· LESSON（5 课，照着做）· FRICTION（用着别扭的地方）· OLD-REPO-MAP · OPENING_PROMPT · baseline/（v1 基线与哈希）
extensions/ skills/ prompts/     pi 包资源（package.json 的 pi 清单指向这里）
config/    AGENTS.md · settings.json · presets.json（不是包资源，要由安装器放进 ~/.pi/agent/）
tools/     pinew.py（装/迁移/更新/退回/体检）· check.py（回归闸，沙箱一条命令）· smoke.py（真机冒烟）· collect-state.py（只读体检）· verify-baseline.py · golden/ · real-gateway/（在真网关上看 pi 的完整请求体）· legacy/（v1 的旧安装器）
dev/       沙箱开发环境：模拟网关、RPC 列命令（seed-check.sh 已并入 tools/check.py）
labs/      八节课的实验脚本与冻结评分脚本（模板，不用重做）
bench/     回归评测台 arena v0.3（重；里程碑时当回归闸）
experimental/  不在 v1 里的东西（edit-fidelity.ts）
archive/   原始证据与旧文档导出（只 grep，不通读）
```

## 开发者（给 Claude Code / 新 session）

先读 `.claude/CLAUDE.md` 指的顺序：`docs/HANDOFF.md` → `docs/STATE.md` → `git log -10`。**不要在仓库根放 `CLAUDE.md`/`AGENTS.md`**——pi 在这里运行时会把它们读进系统提示。沙箱搭建：`dev/README.md`。

## 许可

MIT（见 `LICENSE`）。`extensions/preset.ts` 来自 pi 官方示例（MIT）。
