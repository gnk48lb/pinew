# experimental/ — 不在 v1 里、不会被 `pi install` 加载的东西

`package.json` 里 `pi.extensions` 只指向 `./extensions`，所以这里的文件**不会**被包加载（`dev/seed-check.sh` 里有检查）。要试就 `pi -e experimental/<文件>.ts`，别复制进 `extensions/` 而不量前缀、不写 CHANGELOG。

| 文件 | 做什么 | 状态 |
|---|---|---|
| `edit-fidelity.ts` | 拦住会**悄悄弄坏文件**的 `edit`/`write`：非 UTF-8 文件被改成 U+FFFD、对 CRLF 文件 `write` 变成 LF；“混合换行被统一”只有 pi ≤ 1.5.0 会发生（1.5.1 修了），所以默认关，`PI_EDIT_FIDELITY_LEGACY_EOL=1` 才开。动机：[DS, pi 1.3.0] suite1 里 pi 的 edit 失败约 12%（5/42，Claude Code 1/86）（FACTS J6） | 读 pi 1.3.0 源码写的；**12-11 复核过（FACTS N43、N44）**：用 pi 自带的 edit/write 工具在 pi 1.5.0、1.8.0、1.9.1 上实测（`node tools/pi-roundtrip.mjs <pi dist 目录>`）——混合换行 / 孤立 CR 只在 1.5.0 被改写，1.8.0、1.9.1 保持；Latin-1 文件 edit 变 U+FFFD、对 CRLF 文件 write 变 LF 三个版本都还在；MiniMax 上 edit 失败率约 3.7%/次（不是 12%），也看不出对通过率的影响。**不装进 `extensions/`**：他的文件里有没有非 UTF-8 / CRLF 不知道。装之前要有真例子——FRICTION 里有人报文件被改坏，或让他跑一条只读命令数一数项目里的非 UTF-8 / CRLF 文件；再用 p17（`bench/arena/tasks/p17`，唯一专测这个的题）在真网关上比一次有无这个文件（要他的网关，先说花费） |
