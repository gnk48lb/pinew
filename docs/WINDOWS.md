# 原生 Windows 现状（pinew v2.1.x → 下一版）

最后更新：2026-12-14。**这里写的全是“从代码和文档推出来的”，没有一行在真 Windows 上跑过**——沙箱是 Linux，只能在 Linux 上模拟 Windows 分支。用户（gnk48lb）说“做好之后可能搬回 Windows”，所以先把已知的坑修掉、没测的列清楚；他真要搬时我再一条命令一条命令地带他验证。

## 前提（pi 官方的做法）

- pi 在原生 Windows 上用 **Git Bash** 跑 bash 工具，所以要装 Git for Windows。pi 自己按“你设的 `shellPath` → Git Bash 的常见位置 → PATH 上 git 带的 Git Bash → PATH 上的 bash”的顺序找（pi 1.8.0 源码 `utils/shell`，并且对外导出 `getShellConfig`）。
- 因此 pinew 里凡是“让模型执行的命令”都是 bash 语法（`rm -rf`、`&&`、`$(...)`），在 Git Bash 下含义和 WSL / Linux 一样；`safety-gate` 的命令规则不用改。

## 已处理（v2.1.1 之后在 main 上，下次发版带上）

- **`/verify` 找不到 `sh`**：它原来写死 `sh -c <命令>`，原生 Windows 的 PATH 上通常没有 `sh`，`/verify` 会直接起不来。现在 Linux / macOS / WSL 一字不变（还是 `sh -c`）；Windows 用 pi 自己找到的 Git Bash，并且照 pi 的方式递命令（pi 新版会把命令放进环境变量 `PI_BASH_COMMAND` 或 stdin，因为 Git Bash 会截断很长或多行的 `-c` 参数）；超时用 `taskkill /T /F` 杀整棵进程树（只杀 bash.exe 的话它的子进程还攥着管道，`/verify` 会一直等）。代码在 `extensions/lib/shell.ts`，`tools/check.py` 的组 “windows readiness” 在 Linux 上用注入的“平台 = Windows”和假的 shell 配置把这几条路都真跑了一遍（9 项）。

## 没测过 / 没做（按“搬的时候会不会卡住”排序）

1. **启动脚本 `pq pe pd prv`**：`install --launchers` 写的是 `#!/bin/sh` 脚本，放 `~/.local/bin`；PowerShell / cmd 里用不了，而且 Windows 上没有 `~/.local/bin`（安装器会提示“跳过”）。Windows 要的是 `.cmd`（放在 `pi` 所在目录，那里一定在 PATH 上）或 PowerShell 函数——**还没写**，等他决定搬了再写（需要他在 Windows 上试）。临时办法：直接敲 `pi --preset quick`。
2. **安装器 `tools/pinew.py`**：Windows 上 Python 叫 `python` 或 `py`，不是 `python3`；路径全用 `pathlib` / `os.path`、写文件用 `os.replace`，应该没问题；`update` 的 git 模式要 Git；附件模式换文件夹名（`os.rename`）在 Windows 上如果有程序占着里面的文件会失败。`pi` 在 Windows 上是 `pi.cmd`，`shutil.which("pi")` 能找到，`subprocess` 直接起 `.cmd` 一般可行——**都没测**。
3. **`safety-gate` 的“项目文件夹外”判断**：路径比较区分盘符大小写（`C:\proj` 和 `c:\proj`），可能多问几次；方向是安全的（多问，不会漏拦）。
4. **`delegate`**：用 `node` + pi 的 `cli.js` 起子 agent，不经过 `pi.cmd`，应该可行；没测。
5. **`/undo`**：用 `git`（有 Git for Windows 就有）；大仓库的速度没测。
6. **按键**：pi 文档说 Windows / WSL 上追加跟进消息是 Ctrl+Q、取回排队消息是 Alt+Q（见 `USAGE.md`）；Windows Terminal 里 Alt 组合键的实际表现没测。
7. **`check.py` / 竞技场**：整个测试套件假设 POSIX（`sh`、`/tmp`、`kill -9`），**不会**在 Windows 上跑——它只在我的沙箱里跑，不影响他用。

## 他决定搬回 Windows 时（到时一条一条给他）

先只读：`python tools\pinew.py status`（贴给我）→ 再 `python tools\pinew.py install`（会先列计划、可 `undo`）→ 开 pi 跑 `/verify echo ok`、`/cost`、`/plan` → 把脚本写成 `.cmd` → 回头把这份文件的“没测过”逐条划掉。

## 图形界面路线（alma + herdr）和这份文件的关系

官方文档说 herdr 和 Alma 都有 Windows 版、Alma 能把 herdr 里的 pi 当聊天窗口显示（FACTS N51）；没看到 WSL 的说明。所以如果他想走这条路，最顺的是“全原生 Windows”，也就是先做完上面这份清单。没装没试，不急。
