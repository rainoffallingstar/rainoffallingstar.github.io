# Lessons

硬性事故与踩坑记录。每条都对应代码中的一处防护，改代码前先读这里。

## Colab GPU 被回收（A100 + L4，满载约 2 小时后）

当时 GPU 利用率已经打满，但两个实例仍被回收。原因不是算力不足，而是计算跑在 SSH 会话和后台进程里，Colab 自己的 Notebook 内核长时间没有活动。Colab 只把“内核活动”当作存活信号，GPU 活动不算。

回收之后，SSH 重连又自动开了三台只有 CPU 的机器，其中一台没有记入配置，差点白烧算力。

### 三条生存规则

1. **让工作在 Colab 内核里跑，并周期性证明内核活着。**
   `colab run` 把脚本直接交给新内核执行，分析循环本身就是内核活动。工作进程另外每 15 秒输出一帧 `HEARTBEAT`；控制器在输出静默超过 `--heartbeat-seconds`（默认 480 秒）时查询会话列表，确认分配仍在且硬件型号未变，否则立即中止，不再空等。不要把长任务丢进 `setsid nohup` 后只靠 SSH 保活。

2. **产物边产生边写回本地。**
   每个局面结果一到控制端就原子写入 `tools/.cache/games-gpu/games/<id>/<指纹>/turn-<n>.json`，不攒到结束时才回收。中途回收最多丢掉当前正在算的局面，已完成的部分在下次调用直接复用（同 SGF、同配置会命中同一检查点）。产物只在远端内存或远端磁盘上的设计不可接受。

3. **防误开机：先核验分配，再干活。**
   分配前要求服务器上没有其它活动分配（`require_clean_server`），否则停下排查，而不是在已有账单上再加一台机器。分配后核验会话名对应的硬件确实等于请求的型号（`require_gpu_session`）；如果 CLI 静默退回 CPU，直接中止，不浪费时间与配额。释放只用本次确知的 endpoint，绝不对未知会话执行 `stop`。

## KataGo / Colab 流水线

- **OGS 列表排序**：`ordering=-ended,-id` 会 404，只用 `-ended` 加 `page_size`，并过滤 `ended__isnull=false`。
- **GPU 分配不是总有**：高峰期 A100/L4/G4/H100 都可能返回 `412 precondition failed` 或 `HTTP 503`。默认只按 GPU 档降级 `H100 → G4 → A100 → L4 → T4`，分配不到就停下并提示稍后重试；只有显式 `--allow-cpu` 才在最后降到 CPU。T4 通常能分配，优先用它比苦等高档更快出活。
- **CPU 跑 strong 不现实**：实测官方 Eigen 构建、最新权重、16 核，50 visits 约 44 秒/局面；1000 visits 在 4 分钟超时内一条结果都没出，估计 7～15 分钟/局面。所以 CPU 档把 visits 压到 200、每次 1 局，定位为应急而非批量。真正的加速手段是重试 T4。
- **检查点是跨档复用的关键**：结果与线程数、NN 批、GPU 型号无关，只与 SGF、visits、引擎与权重有关。检查点键只含后者，所以 A100 跑一半换 T4 能续跑；CPU 因引擎不同另起一份。provenance 仍逐局记录实际配置与 run。中断最多丢正在搜索的一两手，因为每个局面返回即原子落盘。
- **租约会在随机时刻断线，要在一档内重试**：T4 实测常在开跑后 1～10 分钟丢掉内核 websocket（日志里 `Connection to remote host was lost`，控制器记为 `Colab 请求超时`/`Colab 连接中断`），不是批次太大，也不是引擎时限。既然每手都落盘，正确做法是同一档内重试（`--attempts`，默认 3）从检查点续跑，而不是报错退出；分配被拒才降档，校验失败才立即停。每完成一局先发布再重试。
- **GitHub API 有速率限制**：未认证每小时 60 次，解析官方引擎/权重时很容易耗尽（`403 rate limit exceeded`）。设置 `GITHUB_PAT` 或 `GH_TOKEN` 后，发往 `api.github.com` 的请求会带 Bearer token（限额 5000/小时）；权重下载走 `media.katagotraining.org`，不带 token。
- **探测分配会泄漏实例**：直接 `colab new` 探测若遇连接重置，会在服务器留下未记录的分配，进而让后续 `412` 更频繁。探测后务必 `colab sessions` 核对并 `colab stop`；正常流水线由 `require_clean_server` 与按 endpoint 释放兜底，并在收尾用 `sweep_orphans` 回收延迟出现的未命名分配。
- **Rengo 对局**：成员关系在 `rengo_black_team`/`rengo_white_team`，只看 `players` 会漏掉或判错颜色。取色时两者都要查。
- **野狐棋谱 ID 超过 JS 安全整数**：`chessid` 是 19 位数字串，转成 `Number` 会丢精度并导致文件 404。索引、路由、`--ids` 全程按字符串处理。
- **野狐时间是 UTC+8**：`starttime`/`endtime` 字段是北京时间，而 `gamestarttime`/`gameendtime` 是 UTC 秒。导入时把前者按 UTC+8 转到 UTC，否则在时间线上整体偏移 8 小时。
- **野狐导入不动 `playerId`**：那个字段是 OGS 账号，`games_sync.py` 用它校验。野狐对局只标 `provider: fox`；OGS 增量游标也只统计 `provider` 为 `ogs` 的条目，避免一局新野狐棋把 OGS 新棋误判成“比最新更旧”。
- **野狐段位编码**：`blackdan`/`whitedan` = 段位 + 17，即 18 = 1 段、19 = 2 段。筛选“1 段以上”时用自己的那一边，对手段位再高也不算。
- **`includeOwnership` 改变缓存语义**：分析请求新增该字段后，旧检查点不含领地数据，检查点键把它纳入身份，避免复用旧结果。
- **强预设的正确性**：分析请求必须 `reportAnalysisWinratesAs: BLACK` 且覆盖 0..N 全部手数；导出时逐位置校验，缺一个就拒绝发布，避免胜率曲线凭空断档。
- **SM 利用率**：`nvidia-smi dmon -s u` 的启动窗口样本不代表稳态，统计时丢弃开始后 1 秒内的样本，并忽略非数字行。T4 在 32/32/1 下实测约 97%，是其余等级的基准锚点。
- **运行信息校验**：GPU 端回报的配置 SHA-256、分析输入 SHA-256、引擎二进制 SHA-256 必须与控制端一致；官方引擎与权重的字节数和 SHA-256 必须匹配官网。任何一项不符就中止，不安装、不发布。
- **检查点复用**：官方产物或分析设置变化会产生新指纹，旧检查点不会被误用。完整检查点可在后续调用中直接导出发布，无需再申请 GPU。
- **Colab 镜像升级到 CUDA 13 会使官方 CUDA 12.8 构建起不来**：2026-12-22 实测 Colab 只带 `libcublas.so.13` / `libnvrtc.so.13`，`ldd` 找不到 `libcublas.so.12` 等，探测直接失败并报 “KataGo CUDA libraries are unavailable or cuDNN is older than 9.8”。worker 在探测失败时会安装固定版本的 `nvidia-cudnn-cu12==9.8.0.87`、`nvidia-cublas-cu12==12.8.4.1`、`nvidia-cuda-nvrtc-cu12==12.8.93`、`nvidia-cuda-runtime-cu12==12.8.90` 到任务临时目录并加入 `LD_LIBRARY_PATH`；换引擎资产时要同步改这些版本号。
- **发布是两次原子写**：先原子写入评审 JSON，再单独原子翻转索引状态为 `ready`。两步之间中断，重跑同一命令即可完成发布。已有且内容不同的完整评审会拒绝覆盖。

## 博客构建

- **`Makefile` 不可靠**：无法处理带空格的目录名，也不复刻 `build.py` 的版本化资源、feed、sitemap、字体校验。统一用 `python build.py build`。
- **重命名/删除内容目录会留下旧产物**：页面或 feed 过时先 `python build.py build --force`。
- **`_site/` 里有别的用户创建的文件时**覆盖会报 `Operation not permitted`，清掉 `_site/` 重建。
- **文件名含 `pdf` 的源码编译成 PDF 而不是 HTML**，与目录无关。
- **字体子集只看 `content/**/*.typ` 与 GB2312 一级字**，不扫描 JS 字符串；页面文案里出现新汉字要重跑 `tools/build_fonts.py`。
- **feed 收录所有已编译的 `/Blog/` 目录**，但首页、时间线、分页还需要在 `posts.typ` 里有条目。
- **部署路径过滤不含 `CNAME`、`AGENTS.md`、`tools/`、`docs/`**：只改这些的提交不会触发部署，需要手动 *Run workflow*。
- **上游模板同步会覆盖站点文件**：受保护路径写在 `.github/.templatesyncignore`，新增站点级目录（如 `vendor/`、`docs/`、`tests/`）要同步加进去。

## 前端

- **待分析不是 0 胜率**：pending 对局的位置没有数据，曲线断开、评估显示“待分析”，不能拿 0 填补，否则会画出误导性的谷底。
- **胜负手评估按落子方视角**：`delta = (黑胜率变化) × (黑方 +1 / 白方 −1)`，阈值 −10/−5/−2/+2 对应严重失误/失误/缓手/改善。
- **单一状态源**：棋盘、滑杆、曲线、手数表共享一个当前手数；键盘、触摸、hash 深链都改同一个状态，避免多份状态不同步。
