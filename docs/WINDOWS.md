# 原生 Windows（pinew v2.3.0 起支持）

最后更新：2026-12-26。用户（gnk48lb）要把 pi 从 WSL 搬回 Windows，Windows 这边不用 herdr。

## 1. 测过什么，没测什么

**测过**：GitHub 提供的真 Windows 机器（Windows Server 2025、Windows PowerShell 5.1、Git 2.56.1、Python 3.12 / 3.15、pi 1.12.0 用官方安装器装），**模型是模拟的**（不花钱、不需要 key）。脚本 `dev/windows_check.py`，任务 `.github/workflows/windows.yml`；以后改扩展、安装器、预检脚本时会自动重跑。覆盖：官方安装器装 pi → 按用户的做法 `git clone` → `pinew.py install / status / compact-at / doctor / update / undo` → 四个启动命令（PowerShell 和 cmd）→ 安全拦截（含 `/c/...` 写法、大小写、pi 的 `powershell` 工具、读 `.ssh`）→ `/undo` 按字节还原（Git 自动换行转换开着）→ `/verify`（Git Bash）→ 子代理 → `/notify test` → 预检、状态收集、会话统计。

**测过（用户的真机，2026-12-26）**：按第 2 节走完（pi 1.12.0、magpie 真网关，n = 1）：magpie 的 Pi 行写配置、clone / 安装 / `compact-at 350k`、`doctor`、bash 是 Git Bash、`/notify test` 弹窗出现、中文输出正常、删文件夹加改文件后 `/undo` 恢复（FACTS N79、N80）。

**没测**：安全门确认框在真机交互界面里的样子（待他确认）；交互界面里的其他按键；`pe` / `pd` / `prv` 在他机器上单独启动；长任务和自动压缩；子代理和 `/verify` 在他机器上。

## 2. 从 WSL 搬过来（一步一步；每步跑完看结果再下一步）

WSL 里的东西一样不动，两边可以同时存在（配置文件夹各是各的）。命令全部在 **Windows Terminal 的 PowerShell** 里敲（不要用 Git Bash 自带的黑窗口）。

0. **需要**：Git for Windows（<https://git-scm.com/download/win>）、Python（`py --version` 有输出）。Node 不用自己装，pi 安装器发现没有会问。
1. **先只读看一眼**（不改任何东西，把输出贴回来）：

   ```
   $PSVersionTable.PSVersion.ToString(); foreach ($c in 'git','py','python','node','pi','wsl') { $x = Get-Command $c -ErrorAction SilentlyContinue; "$c -> $(if ($x) { $x.Source.Replace($HOME,'~') } else { 'not found' })" }; Get-ChildItem $HOME\.pi\agent -Name -ErrorAction SilentlyContinue
   ```

2. **装 pi**（官方安装器，装到 `~\.pi`，装的是当时最新版；上面测过的是 1.12.0）：

   ```
   irm https://pi.dev/install.ps1 | iex
   ```

   它可能问两个问题（没有 Node 时问要不要装 Node；要不要把 pi 加进 PATH），都直接回车（= 是）。装完**关掉终端重开**，跑 `pi --version; node --version; git --version` 有版本号就好。
3. **让 magpie 给它配模型**（不用从 WSL 复制带 key 的文件）：打开 magpie → Agent 页 → **Pi** 那一行（不是标着 WSL 的那一行）→ 选和 WSL 里一样的 `MiniMax-M3.1-Flash`（minimax-code 那一路）。magpie 会自己写 pi 的 `models.json` / `settings.json`。然后 `pi --list-models magpie` 能列出模型就对了。
   - 看不到 Pi 那一行：把 magpie 退出重开。还不行就用备用办法，只复制模型配置（里面有网关 key，别打开、别贴出来），之后开 `pi` 敲 `/model` 选一次：

     ```
     $src = wsl -e sh -c 'wslpath -w ~/.pi/agent'; New-Item -ItemType Directory -Force $HOME\.pi\agent | Out-Null; Copy-Item "$src\models.json" $HOME\.pi\agent\; Get-ChildItem $HOME\.pi\agent -Name
     ```

4. **拿 pinew**：`git clone https://github.com/gnk48lb/pinew $HOME\pinew`
5. **装 pinew**：`py $HOME\pinew\tools\pinew.py install --create --launchers`（先列计划、写完读回核对、可 `undo`）。
6. **压缩点**：`py $HOME\pinew\tools\pinew.py compact-at 350k`（要放在第 3 步之后：它按 `models.json` 里的模型算）。
7. **验收**（magpie 要开着）：`py $HOME\pinew\tools\pinew.py doctor` 说“一切正常”；`pq` / `pe` / `pd` / `prv` 能开；让它删一个目录，看安全门弹确认框；`/undo` 一次；`/notify test` 一次。

## 3. 和 WSL 里不一样的地方

| 事情 | WSL | Windows |
|---|---|---|
| 跑 pinew 的脚本 | `python3 ~/pinew/tools/…` | `py $HOME\pinew\tools\…`（PowerShell 不会替外部程序展开 `~`） |
| 启动命令 `pq pe pd prv` | `~/.local/bin` 里的 sh 脚本 | 和 pi 同一个文件夹（`~\.pi\agent\bin`）里的 `.cmd` |
| 长一点的任务 | `-p "$(cat task.md)"` | `-p "@task.md"`（**引号不能少**；`-p (Get-Content …)` 会在第一个换行处断掉） |
| 无人值守 | `PINEW_VERIFY_TRUST=1 pd --verify -p …` | `$env:PINEW_VERIFY_TRUST = "1"; pd --verify -p "@task.md"`（这个开关留到关窗口为止） |
| 把汇报存成文件 | `> report.md 2> run.log` | `cmd /c "pd --verify -p @task.md > report.md 2> run.log"`（PowerShell 5.1 自己的 `>` 会写成 UTF-16、中文变乱码） |
| 检查命令（`.pi/verify.json`） | sh 写法 | 在 **Git Bash** 里跑，写法照旧；但 Python 叫 `python` 或 `py`，一般没有 `python3` |

另外：

- **项目放在 Windows 自己的盘上**。别从 Windows 打开 `\\wsl.localhost\…` 里的项目（很慢，git 还会拒绝）。需要 Linux 环境的项目继续在 WSL 里用 WSL 的 pi。
- **Git Bash**：pi 1.12.0 先找 `Program Files`，再靠 PATH 里的 git 问出安装位置（要 **Git 2.47+**，装在别的盘也行）；两样都不中就用 PATH 里第一个 `bash.exe`，装了 WSL 的机器上那多半是 WSL 的，命令会跑进 Linux。Git 太旧时：更新 Git，或在 `settings.json` 写 `"shellPath"`。确认办法（不花钱）：在 pi 里敲 `!uname -s`，应是 `MINGW64…`，不是 `Linux`。
- pi 有个可选的 `powershell` 工具，pinew 没开；开了也过安全门，只读档（`prv`）和计划模式里不让用。
- 真网关的量测脚本（`compact-check` / `live-check` / `delegate-check`）只在 WSL 里能跑（要建软链接），日常用不着。
- 不想在 Windows 用了：`py $HOME\pinew\tools\pinew.py undo --all`，回 WSL 照旧用。

## 4. 给以后的 session：实现要点

- 安装器：启动脚本是 `.cmd`（CRLF、`@"%~dp0pi.cmd" … %*`）；子进程读写一律 UTF-8；`settings.json` 里的包路径用相对路径，跨盘符时用绝对路径；覆盖写 `os.replace` 被占用时重试；`update` 换版本后用 `subprocess` 重跑自己（Windows 的 `exec` 会提前交还终端）。
- 安全门：Windows 的删除 / 格式化 / 注册表 / 关机 / 杀进程 / 打印环境变量写法都算；`/c/...`、`/mnt/c/...` 按 pi 的 `normalizeWindowsShellPath` 认成盘符路径；比较不分大小写；`%TEMP%` 的短名（`NAME~1`）也认；**文件工具里的 `/tmp/x` 是 `C:\tmp\x`**（只有 Git Bash 把 `/tmp` 当 `%TEMP%`），所以照样问。
- `/undo`：快照和还原用 `core.autocrlf=false`；项目开了 autocrlf 时再 `git add --renormalize`。
- magpie 给 pi 写什么（读 `github.com/yetone/magpie` 源码，2026-12-26，FACTS N78）：在它的 Pi 行选模型 → 写 `models.json` 的 `providers.magpie` 和 `settings.json` 的 `defaultProvider` / `defaultModel`（首次写之前各留一份 `.before-magpie`）；有决策 / 图像模型时另写 `extensions/magpie.ts`（首行 `// magpie: written by magpie`）。WSL 里的 pi 在它那边是另一行（`pi@wsl:<发行版>`）。
- `.gitattributes`：所有文件 LF 检出（否则 Windows 上的 clone 和 WSL 的不一样、补丁算坏）。
- 预检：Git Bash 按 pi 1.11.0 的顺序找；不用 `C:\Windows\System32\bash.exe`（那是 WSL）。
- CI 的坑：从 pwsh 里开 Windows PowerShell 5.1 要先去掉 `PSModulePath`；pi 安装器的提问可以用标准输入回 `y`；日志用 `gh api repos/gnk48lb/pinew/actions/jobs/<id>/logs` 读得到。
- herdr / Alma：用户在 Windows 上不用（2026-12-25 决定）；`herdr-blocked.ts` 在 herdr 外什么都不做。
