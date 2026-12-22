# Games GPU analysis

Run from the blog root with Python 3.10+, Go, and the authenticated Google Colab CLI on `PATH`. The pipeline has been checked against Colab CLI 0.8.1. `colab usage` verifies account access without allocating a runtime. Build the review-capable `sgf2gif` submodule first.

```sh
mkdir -p tools/.cache/games-gpu
go -C vendor/sgf2gif build -trimpath -o "$PWD/tools/.cache/games-gpu/sgf2gif" .
python3 tools/games_fox.py                    # optional: import the Fox player's latest games
python3 tools/games_colab.py --list-tiers   # 查看 GPU 等级与并行预设
python3 tools/games_colab.py --tier T4
```

## GPU tiers

Colab CLI accepts `--gpu T4|L4|G4|A100|H100`. Each tier has its own parallelism preset; `--tier <name>` (or `--gpu <name>`) selects the starting tier, and any explicit flag overrides the preset.

```sh
python3 tools/games_colab.py --list-tiers
```

| Tier | VRAM | Positions | NN batch | Search threads | Games/run | Engine s | Wall s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T4 | 16 GB | 32 | 32 | 1 | 2 | 660 | 900 |
| L4 | 24 GB | 48 | 48 | 1 | 3 | 900 | 1200 |
| A100 | 40 GB | 80 | 80 | 2 | 5 | 1200 | 1500 |
| G4 | 96 GB | 96 | 96 | 2 | 6 | 1200 | 1500 |
| H100 | 80 GB | 128 | 128 | 2 | 8 | 1500 | 1800 |
| CPU | — | 8 | — | 2 | 1 | 2400 | 2600 |

CPU is an emergency tier with `maxVisits` capped at 200; the Eigen backend is not viable for a full backfill. Pass `--allow-cpu` to include it in degradation. The Eigen build ships as an extracted AppImage; the worker adds its bundled `usr/lib` to `LD_LIBRARY_PATH` so dependencies such as `libzip.so.4` resolve.

T4 is the measured anchor (mean SM ~97% at 32/32/1). The wider presets scale concurrent positions with SM count and memory; they are starting points, so confirm the mean SM reading on a short `--no-publish` run and adjust in pairs (`--positions` with `--nn-batch`).

### Degradation

GPU allocation is sometimes refused (`412 precondition failed`, `HTTP 503`, capacity or entitlement limits). By default the controller steps down **through GPUs only**:

```text
H100 → G4 → A100 → L4 → T4
```

`--tier A100` tries A100, then L4, then T4, and stops. It does **not** fall back to CPU unless you pass `--allow-cpu`, because the CPU (Eigen) backend is far too slow for the strong preset — minutes per position, hundreds of hours for a full backfill.

```sh
python3 tools/games_colab.py --tier A100              # GPUs only; stops if none allocate
python3 tools/games_colab.py --tier A100 --allow-cpu   # last resort: CPU (visits capped at 200)
python3 tools/games_colab.py --tier CPU                # CPU only, visits 200
```

When no GPU can be allocated and `--allow-cpu` is absent, the run stops with a hint to rerun later or add `--allow-cpu`. The T4 tier has allocated reliably; preferring `--tier T4` avoids waiting on scarce high-tier cards.

### Checkpoint reuse across tiers

GPU tiers share the same CUDA build, so a game half-finished on A100, L4 or T4 reuses the completed positions when a later attempt lands on a different GPU tier. The checkpoint key covers only what changes results: SGF content, `maxVisits`, engine + weights SHA-256, and the Black-perspective override. Threads, NN batch size and GPU model are excluded. CPU uses a different engine hash, so it starts its own checkpoint; the review provenance records the exact config and run for every turn regardless of which tier produced it.

`--no-degrade` stays on the requested tier and fails instead of stepping down. `--tier CPU` runs CPU-only directly.

The main command takes up to `--max-games` pending games from `content/Games/data/index.json` in index order (default per tier). Each game needs a matching `<id>.sgf` with rules and komi accepted by the submodule. Use `--ids 123 456` to select pending games or `--prepare` to validate and save the queries before requesting hardware. The strong preset analyzes every position, including the initial and final board, at 1,000 visits from Black's perspective. One KataGo analysis process reads the prepared JSONL for all selected games.

The resolver checks the [GitHub latest formal release](https://api.github.com/repos/lightvector/KataGo/releases/latest) and the [official kata1 training catalog sorted by publication time](https://katagotraining.org/api/networks/?format=json&ordering=-created_at) on every invocation. It verifies the engine archive and weights in the GPU runtime against the official SHA-256 digests and sizes. Run `python3 tools/games_colab.py --resolve --verify-artifacts` to download and independently check both files locally. The CUDA asset selector currently uses Linux x64 with CUDA 12.8 and cuDNN 9.8. Update the selector if a future formal release changes its supported CUDA builds.

The official CUDA 12.8 build needs `libcublas.so.12`, `libnvrtc.so.12` and `libcudart.so.12`. Colab images are not pinned and may only ship CUDA 13 libraries (`libcublas.so.13`, `libnvrtc.so.13`). When the bundled libraries fail the `ldd`/cuDNN probe, the worker installs pinned `nvidia-cudnn-cu12==9.8.0.87`, `nvidia-cublas-cu12==12.8.4.1`, `nvidia-cuda-nvrtc-cu12==12.8.93` and `nvidia-cuda-runtime-cu12==12.8.90` wheels into the job's temporary directory and prepends their `lib` directories to `LD_LIBRARY_PATH`. Bump those pins only together with the engine asset's CUDA version.

## Measurement and retries

The controller keeps the run alive inside Colab's own kernel. Colab reclaims a runtime when the notebook kernel is idle, even if the GPU is busy, and a reclaimed allocation can make a reconnect start a fresh CPU-only machine. Four guards prevent that:

- `colab run` executes the job in the kernel, and the worker emits a `HEARTBEAT` frame every 15 s, so the kernel stays active. If frame output goes quiet for `--heartbeat-seconds` (default 480), the controller re-checks the session list and aborts if the allocation vanished or changed hardware.
- Every validated position is checkpointed to local disk the moment it arrives, so a reclamation loses at most the in-flight position. The next invocation reuses the completed checkpoints.
- Colab can also drop a lease's kernel websocket at a random point, sometimes minutes into a run. The controller treats a dropped connection (`Colab 请求超时`, `Colab 连接中断`, `HTTP 502/503/504`) as transient and retries the same tier up to `--attempts` times (default 3), resuming from checkpoints each time. An allocation refusal still degrades to the next tier; a validation or verification failure stops immediately. Any finished game is published before the retry.
- Before allocating, the controller refuses to run while any other assignment exists (`require_clean_server`). After allocating, it confirms the session's hardware equals the requested GPU (`require_gpu_session`) and aborts if the CLI fell back to CPU.

Options include `--tier`/`--gpu`, `--max-games`, `--wall-seconds`, `--analysis-seconds`, `--heartbeat-seconds`, and `--attempts`. Colab CLI uses one uniquely named runtime with an isolated state file. It releases that runtime on exit, and the controller releases only the endpoint it knows, checking server assignments and retrying by that exact endpoint if needed. With Colab CLI 0.8.1 installed as a Python entry point, it can also look up the original notebook request if the allocation response is lost.

`nvidia-smi dmon` samples the GPU’s SM utilization once per second after KataGo starts handling requests. The run log reports the mean and sample count against the 80% target. Use a representative game and `--no-publish` when testing settings. For a sustained reading below the target, rerun with a larger paired `--positions` and `--nn-batch` such as `48` and `48`, then compare the mean and elapsed search time. A short job can yield too few samples to evaluate the target.

Each validated final position is checkpointed under `tools/.cache/games-gpu/`. Repeat the command with the same SGFs and analysis settings to submit only missing positions. Changes to the official artifacts or analysis settings create a separate checkpoint. A complete checkpoint can be exported and published on a later invocation without allocating a GPU. Each review includes the exact config and its digest, the engine and weight identities and digests, GPU and driver details, SM samples, and the analysis attempt for each turn.

The pipeline stages the review, validates all positions through `sgf2gif`, publishes the review with an atomic rename, and then changes the index entry to `ready` with a separate atomic rename. The `ready` entry is the publication marker. If the process stops between those two writes, rerun the same command to finish publication. A pending replay is replaced only if its replay fields match the completed review. A changed SGF or a different complete review stops publication. Schedule this step after other edits to the Games index have finished.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tools -p 'games_gpu_test.py'
```

Operational incidents and their code guards are recorded in [`Lessons.md`](Lessons.md).
