#!/usr/bin/env python3
"""Prepare Games queries, run a bounded Colab batch, and publish validated reviews."""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
import uuid

from games_data import compact_bytes as compact_replay
from games_gpu_worker import PREFIX, compact, download_verified, file_sha256, open_url

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / 'tools/.cache/games-gpu'
RELEASES = 'https://api.github.com/repos/lightvector/KataGo/releases/latest'
NETWORKS = 'https://katagotraining.org/api/networks/?format=json&ordering=-created_at'
ENGINE_VARIANT = 'cuda12.8-cudnn9.8.0-linux-x64'
CPU_ENGINE_VARIANT = 'eigenavx2-linux-x64'
Position = tuple[str, int]

# One preset per Colab accelerator, ordered fastest-first for degradation.
# Concurrency follows SM count and memory: `positions` is the number of board
# positions analyzed in one NN batch group, `nn_batch` the KataGo
# `nnMaxBatchSize`, `search_threads` the searches run beside each other. T4 is
# the measured anchor (~97% SM at 32/32/1); wider cards add positions until
# memory or the search pipeline saturates. The wall and engine seconds bound one
# `colab run` invocation. CPU is the final fallback when no GPU can be
# allocated; it requests no accelerator and uses the Eigen build with many
# analysis threads instead of an NN batch.
GPU_TIERS = {
    'T4': {'gpu': 'T4', 'device': 'gpu', 'memory_gb': 16, 'positions': 32, 'nn_batch': 32,
           'search_threads': 1, 'max_games': 2, 'visits': 1000,
           'analysis_seconds': 660, 'wall_seconds': 900},
    'L4': {'gpu': 'L4', 'device': 'gpu', 'memory_gb': 24, 'positions': 48, 'nn_batch': 48,
           'search_threads': 1, 'max_games': 3, 'visits': 1000,
           'analysis_seconds': 900, 'wall_seconds': 1200},
    'A100': {'gpu': 'A100', 'device': 'gpu', 'memory_gb': 40, 'positions': 80, 'nn_batch': 80,
             'search_threads': 2, 'max_games': 5, 'visits': 1000,
             'analysis_seconds': 1200, 'wall_seconds': 1500},
    'G4': {'gpu': 'G4', 'device': 'gpu', 'memory_gb': 96, 'positions': 96, 'nn_batch': 96,
           'search_threads': 2, 'max_games': 6, 'visits': 1000,
           'analysis_seconds': 1200, 'wall_seconds': 1500},
    'H100': {'gpu': 'H100', 'device': 'gpu', 'memory_gb': 80, 'positions': 128, 'nn_batch': 128,
             'search_threads': 2, 'max_games': 8, 'visits': 1000,
             'analysis_seconds': 1500, 'wall_seconds': 1800},
}
# CPU is an emergency fallback, not a batch engine: the Eigen backend is far too
# slow for the strong preset (minutes per position), so the CPU preset caps
# visits and is only used when `--allow-cpu` is passed.
CPU_TIER = {'gpu': None, 'device': 'cpu', 'memory_gb': 0, 'positions': 8, 'nn_batch': 0,
            'search_threads': 2, 'max_games': 1, 'visits': 200,
            'analysis_seconds': 2400, 'wall_seconds': 2600}
# Fastest-first order used to step down until an allocation succeeds. CPU is
# appended only when the caller opts in.
DEGRADE_ORDER = ('H100', 'G4', 'A100', 'L4', 'T4')
TIERS = {**GPU_TIERS, 'CPU': CPU_TIER}
# `None` means "inherit from the tier preset"; anything set on the command line wins.
PROFILE_FIELDS = ('gpu', 'device', 'max_games', 'positions', 'search_threads', 'nn_batch',
                  'visits', 'analysis_seconds', 'wall_seconds')


def resolve_profile(tier: str | None, gpu: str | None) -> dict:
    if tier and gpu and tier != gpu:
        raise ValueError(f'--tier {tier} 与 --gpu {gpu} 冲突')
    name = tier or gpu or 'T4'
    if name not in TIERS:
        raise ValueError(f'未知 GPU 等级 {name}，可选 {", ".join(TIERS)}')
    return dict(TIERS[name])


def degrade_chain(name: str, *, allow_cpu: bool = False) -> list[str]:
    """Tiers to try, starting at `name` and stepping down through faster cards.

    CPU is appended only when `allow_cpu` is set; otherwise a run that cannot
    allocate stops instead of crawling on CPU. Asking for CPU directly tries
    only CPU.
    """
    if name == 'CPU':
        return ['CPU']
    if name not in DEGRADE_ORDER:
        raise ValueError(f'未知 GPU 等级 {name}，可选 {", ".join([*DEGRADE_ORDER, "CPU"])}')
    chain = list(DEGRADE_ORDER[DEGRADE_ORDER.index(name):])
    if allow_cpu:
        chain.append('CPU')
    return chain


def is_allocation_failure(text: str) -> bool:
    """True when the batch stopped because Colab could not hand out a runtime."""
    return bool(re.search(r'分配被拒绝|precondition failed|TooManyAssignments|HTTP 50[234]|'
                          r'Backend rejected accelerator|容量|quota|capacity', text, re.IGNORECASE))


# A Colab lease can drop its kernel websocket at any moment, often after a few
# minutes. Checkpoints make these drops cheap to recover from, so retrying the
# same tier beats stopping; the engine window is not the limiting factor.
TRANSIENT_FAILURE = re.compile(
    r'Colab 请求超时|Colab 连接中断|HTTP 50[234]|分配服务暂时不可用|'
    r'从 Colab 会话列表消失|分配可能已被回收')


def recover_action(text: str, *, attempt: int, attempts: int, progressed: bool,
                   last_tier: bool) -> str:
    """Choose what to do after a failed batch.

    ``degrade`` moves to the next tier, ``retry`` reruns the same tier (resuming
    from checkpoints), and ``stop`` ends the invocation.
    """
    if is_allocation_failure(text):
        return 'stop' if last_tier else 'degrade'
    if attempt >= attempts:
        return 'stop'
    if TRANSIENT_FAILURE.search(text) or progressed:
        return 'retry'
    return 'stop'


def fetch_json(url: str) -> dict:
    with open_url(url) as response:
        return json.load(response)


def timestamp(text: str) -> datetime:
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def artifact(name: str, url: str, sha: str, size: int, published: str, source: str) -> dict:
    if not re.fullmatch(r'[a-zA-Z0-9._+-]+', name) or not re.fullmatch(r'[a-f0-9]{64}', sha or ''):
        raise ValueError(f'无效的官方文件名或 SHA-256（{name}）')
    if type(size) is not int or size <= 0 or urlparse(url).scheme != 'https':
        raise ValueError(f'无效的官方下载信息（{name}）')
    timestamp(published)
    return {'name': name, 'url': url, 'sha256': sha, 'size': size,
            'publishedAt': published, 'source': source}


def resolve_engine(device: str = 'gpu') -> dict:
    """Return the official KataGo build for the device.

    CUDA builds track the latest release. CPU (Eigen) builds are only shipped
    on some releases, so fall back through recent formal tags until one has an
    `eigenavx2` Linux asset.
    """
    if device == 'cpu':
        return resolve_cpu_engine()
    release = fetch_json(RELEASES)
    tag = release['tag_name']
    if release['draft'] or release['prerelease'] or not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
        raise ValueError('GitHub 未返回正式 KataGo 发行版')
    name = f'katago-{tag}-{ENGINE_VARIANT}.zip'
    asset = next((entry for entry in release['assets'] if entry['name'] == name), None)
    expected = f'https://github.com/lightvector/KataGo/releases/download/{tag}/{name}'
    if asset is None or asset['browser_download_url'] != expected:
        raise ValueError(f'{tag} 没有 {ENGINE_VARIANT} 官方构建')
    return artifact(name, expected, (asset.get('digest') or '').removeprefix('sha256:'),
                    asset['size'], release['published_at'], RELEASES)


def resolve_cpu_engine() -> dict:
    releases = fetch_json(RELEASES.replace('/latest', '?per_page=30'))
    if not isinstance(releases, list):
        releases = [releases]
    for release in releases:
        tag = release.get('tag_name', '')
        if release.get('draft') or release.get('prerelease') or not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
            continue
        name = f'katago-{tag}-{CPU_ENGINE_VARIANT}.zip'
        expected = f'https://github.com/lightvector/KataGo/releases/download/{tag}/{name}'
        asset = next((entry for entry in release['assets'] if entry['name'] == name), None)
        if asset is not None and asset['browser_download_url'] == expected:
            return artifact(name, expected, (asset.get('digest') or '').removeprefix('sha256:'),
                            asset['size'], release['published_at'], RELEASES)
    raise ValueError('找不到官方 KataGo Eigen（CPU）构建')


def resolve_network() -> dict:
    url = NETWORKS
    seen = set()
    while url:
        parsed = urlparse(url)
        if (parsed.scheme, parsed.netloc, parsed.path) != ('https', 'katagotraining.org', '/api/networks/') or url in seen:
            raise ValueError('无效的 KataGo 官方分页链接')
        seen.add(url)
        page = fetch_json(url)
        entries = [item for item in page['results'] if not item['is_random'] and item.get('model_file')
                   and urlparse(item['run']).path == '/api/runs/kata1/']
        if entries:
            newest = max(entries, key=lambda item: timestamp(item['created_at']))
            name = newest['name']
            model = f'https://media.katagotraining.org/uploaded/networks/models/kata1/{name}.bin.gz'
            if newest['model_file'] != model:
                raise ValueError(f'{name} 的权重地址未通过检查')
            return artifact(name, model, newest['model_file_sha256'], newest['model_file_bytes'],
                            newest['created_at'], NETWORKS)
        url = page['next']
    raise ValueError('找不到正式发布的 kata1 权重')


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(data)
            os.fchmod(out.fileno(), mode)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            temporary.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


@contextmanager
def exclusive(path: Path):
    with path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f'已有 GPU 任务使用 {path}') from error
        yield


def read_index(raw: bytes) -> dict:
    index = json.loads(raw)
    if type(index.get('schemaVersion')) is not int or index['schemaVersion'] != 1 or not isinstance(index.get('games'), list):
        raise ValueError('Games 索引不符合 schemaVersion 1')
    ids = set()
    for item in index['games']:
        game_id = item.get('id')
        if (not valid_game_id(game_id) or game_id in ids or item.get('review') != f'{game_id}.json'
                or item.get('sgf') != f'{game_id}.sgf' or item.get('status') not in ('ready', 'pending')):
            raise ValueError(f'无效的索引条目（{game_id}）')
        ids.add(game_id)
    return index


def valid_game_id(value) -> bool:
    """OGS ids are small ints; Fox ids are 19-digit strings beyond int64-safe JSON."""
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and value.isdigit() and value[0] != '0'


def unchanged_sgf(path: Path, item: dict, sha: str) -> bool:
    return item.get('sgfSha256', sha) == sha and file_sha256(path) == sha


def publish(index_path: Path, item: dict, sgf_sha: str, review: bytes) -> None:
    # Always store schema v2: no per-move boards, trimmed search trees.
    review = compact_replay(review)
    replacement = json.loads(review)
    if (replacement.get('schemaVersion') != 2 or not isinstance(replacement.get('moves'), list)
            or not isinstance(replacement.get('positions'), list)
            or len(replacement['positions']) != len(replacement['moves']) + 1):
        raise ValueError(f'{item["id"]} 的评审未包含所有位置')
    raw = index_path.read_bytes()
    index = read_index(raw)
    current = next((entry for entry in index['games'] if entry['id'] == item['id']), None)
    if current is None or any(current[key] != item[key] for key in ('sgf', 'review', 'status')):
        raise ValueError(f'索引中 {item["id"]} 的发布条目已更改')
    if current['status'] != 'pending' or not unchanged_sgf(index_path.parent / current['sgf'], current, sgf_sha):
        raise ValueError(f'{item["id"]} 的 SGF 或发布状态已更改')
    dest = index_path.parent / current['review']
    previous = dest.read_bytes() if dest.exists() else None
    previous_compact = compact_replay(json.loads(previous)) if previous is not None else None
    if previous_compact is not None and previous_compact != review:
        replay = json.loads(previous_compact)
        replacement = json.loads(review)
        if (replay.get('schemaVersion') != 2 or 'positions' not in replay
                or replay['positions'] is not None or any(
                    replacement.get(key) != value for key, value in replay.items() if key != 'positions')):
            raise ValueError(f'已有不同的评审文件 {dest}')
    if index_path.read_bytes() != raw or (dest.read_bytes() if dest.exists() else None) != previous:
        raise ValueError(f'{item["id"]} 的索引或评审在发布时已更改')
    if previous != review:
        atomic_write(dest, review)
    if (dest.read_bytes() if dest.exists() else None) != review or not unchanged_sgf(
            index_path.parent / current['sgf'], current, sgf_sha):
        raise ValueError(f'{item["id"]} 的评审或 SGF 在发布时已更改')
    if index_path.read_bytes() != raw:
        raise ValueError('Games 索引在发布时已更改；重新运行以使用最新索引')
    current['status'] = 'ready'
    atomic_write(index_path, json_bytes(index))


def config_text(args: argparse.Namespace, device: str = 'gpu') -> str:
    if device == 'cpu':
        settings = {'maxVisits': args.visits, 'numAnalysisThreads': args.positions,
                    'numSearchThreadsPerAnalysisThread': args.search_threads,
                    'reportAnalysisWinratesAs': 'BLACK', 'logToStderr': 'true'}
    else:
        settings = {'maxVisits': args.visits, 'numAnalysisThreads': args.positions,
                    'numSearchThreadsPerAnalysisThread': args.search_threads, 'nnMaxBatchSize': args.nn_batch,
                    'cudaDeviceToUse': 0, 'cudaUseFP16': 'true', 'cudaUseNHWC': 'true',
                    'reportAnalysisWinratesAs': 'BLACK', 'logToStderr': 'true'}
    return ''.join(f'{key} = {value}\n' for key, value in settings.items())


def prepare_query(executable: Path, sgf: Path, game_id: int | str, visits: int) -> dict:
    completed = subprocess.run([executable, '-review-query', str(game_id), '-input', sgf],
                               capture_output=True, check=False, timeout=30)
    if completed.returncode:
        raise ValueError(f'{sgf.name} 无法生成询问：{completed.stderr.decode(errors="replace").strip()}')
    query = json.loads(completed.stdout)
    if (query.get('id') != str(game_id) or not isinstance(query.get('moves'), list)
            or query.get('analyzeTurns') != list(range(len(query['moves']) + 1))
            or query.get('includeOwnership') is not True
            or query.get('overrideSettings') != {'reportAnalysisWinratesAs': 'BLACK'}):
        raise ValueError(f'{sgf.name} 未生成完整的黑方视角分析请求')
    return {**query, 'maxVisits': visits}


def positions(queries: list[dict]) -> set[Position]:
    return {(query['id'], turn) for query in queries for turn in query['analyzeTurns']}


def incomplete_queries(queries: list[dict], done: set[Position]) -> list[dict]:
    missing = []
    for query in queries:
        turns = [turn for turn in query['analyzeTurns'] if (query['id'], turn) not in done]
        if turns:
            missing.append({**query, 'analyzeTurns': turns})
    return missing


def result_key(result: dict, allowed: set[Position]) -> Position:
    key = result.get('id'), result.get('turnNumber')
    root = result.get('rootInfo')
    if (not isinstance(key[0], str) or type(key[1]) is not int or key not in allowed
            or result.get('error') or result.get('warning') or result.get('noResults')
            or result.get('isDuringSearch') is not False
            or not isinstance(root, dict) or type(root.get('visits')) is not int or root['visits'] < 1
            or not isinstance(result.get('moveInfos'), list)):
        raise ValueError(f'无效的 KataGo 响应（{key}）：{result.get("error", "结果不完整或位置不匹配")}')
    for field in ('winrate', 'scoreLead'):
        value = root.get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or (field == 'winrate' and not 0 <= value <= 1):
            raise ValueError(f'无效的 KataGo {field}（{key}）')
    return key


class GameCheckpoint:
    def __init__(self, path: Path, query: dict, sgf_sha: str):
        self.path = path
        self.query = query
        self.sgf_sha = sgf_sha
        self.expected = positions([query])
        self.results = {}
        self.path.mkdir(parents=True, exist_ok=True)
        for file in sorted(self.path.glob('turn-*.json')):
            data = json.loads(file.read_bytes())
            key = result_key(data['result'], self.expected)
            if file.name != f'turn-{key[1]}.json':
                raise ValueError(f'检查点位置不匹配（{file}）')
            self.results[key] = data

    def record(self, key: Position, result: dict, attempt: str) -> None:
        if key in self.results:
            raise ValueError(f'KataGo 返回重复位置（{key}）')
        data = {'attempt': attempt, 'result': result}
        atomic_write(self.path / f'turn-{key[1]}.json', json_bytes(data))
        self.results[key] = data


def export_review(executable: Path, index: Path, item: dict, game: GameCheckpoint,
                  cache: Path, config: str) -> bytes:
    with tempfile.TemporaryDirectory(dir=game.path) as scratch:
        scratch = Path(scratch)
        source = index.parent / item['sgf']
        sgf = scratch / item['sgf']
        raw_sgf = source.read_bytes()
        if hashlib.sha256(raw_sgf).hexdigest() != game.sgf_sha:
            raise ValueError(f'{source} 已更改')
        sgf.write_bytes(raw_sgf)
        result_file = scratch / 'analysis.jsonl'
        result_file.write_bytes(b''.join(compact(data['result']) + b'\n' for _, data in sorted(game.results.items())))
        output = scratch / 'review.json'
        completed = subprocess.run([executable, '-input', sgf, '-review-analysis', result_file,
                                    '-review-json', output], capture_output=True, timeout=60)
        if completed.returncode:
            raise ValueError(f'{source.name} 无法导出评审：{completed.stderr.decode(errors="replace").strip()}')
        review = json.loads(output.read_bytes())
        if (review.get('schemaVersion') != 1 or not isinstance(review.get('moves'), list)
                or not isinstance(review.get('positions'), list)
                or len(review['moves']) != len(game.query['moves'])
                or len(review['positions']) != len(game.expected)):
            raise ValueError(f'{sgf.name} 的评审未包含所有位置')
        attempt_ids = sorted({data['attempt'] for data in game.results.values()})
        attempts = [json.loads((cache / 'runs' / attempt / 'runtime.json').read_bytes()) for attempt in attempt_ids]
        config_sha = hashlib.sha256(config.encode()).hexdigest()
        if any(run['configSha256'] != config_sha for run in attempts):
            raise ValueError(f'{sgf.name} 的分析配置 SHA-256 不匹配')
        review['provenance'] = {
            'sgfSha256': game.sgf_sha, 'querySha256': hashlib.sha256(compact(game.query)).hexdigest(),
            'analysisSha256': file_sha256(result_file), 'exporterSha256': file_sha256(executable),
            'config': config, 'configSha256': config_sha, 'runs': attempts,
            'runByTurn': [data['attempt'] for _, data in sorted(game.results.items())],
        }
        return json_bytes(review)


SESSION_LINE = re.compile(
    r'\[([^]]*)\] (\S+) \| Hardware: ([^|]+?) \| Shape: ([^|]+?) \| Variant: ([^|]+?)'
    r'(?: \| Status: (.+))?$')


def parse_sessions(text: str) -> dict[str, dict]:
    table = {}
    for line in text.splitlines():
        match = SESSION_LINE.fullmatch(line.strip())
        if match:
            table[match[2]] = {'name': match[1], 'hardware': match[3].strip(),
                               'shape': match[4].strip(), 'variant': match[5].strip(),
                               'status': (match[6] or '').strip() or None}
    return table


def session_listing(cli: list[str], *, attempts: int = 3) -> dict[str, dict]:
    """List Colab sessions, retrying a transient CLI connection failure.

    The sessions probe runs before and after every batch, so a momentary
    websocket drop here would otherwise abort a healthy run.
    """
    result = None
    for attempt in range(1, attempts + 1):
        result = subprocess.run([*cli, 'sessions'], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=30)
        if result.returncode == 0:
            break
        if attempt < attempts:
            time.sleep(2 * attempt)
    if result.returncode:
        raise ValueError(f'Colab sessions 失败：{colab_issue(result.stderr + result.stdout)}')
    found = parse_sessions(result.stdout)
    if not found and 'No active sessions found on server.' not in result.stdout:
        raise ValueError('无法验证 Colab 会话列表格式')
    return found


def reap_orphan(cli: list[str], name: str, attempted: set[str], before: dict) -> None:
    """Stop a late-appearing assignment from a lost allocation POST.

    A refused or timed-out POST can still allocate a runtime whose response we
    never see; it then surfaces in `colab sessions` as an unnamed (`?`) entry
    after this run has already released. Only reap entries that were absent in
    `before`, have no local name, and use a GPU tier this run tried.
    """
    for endpoint, entry in session_listing(cli).items():
        if endpoint in before or entry['name'] != '?' or entry['hardware'] not in attempted:
            continue
        subprocess.run([*cli, 'stop', '--session', endpoint], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
        print(f'已回收 {name} 遗留的未命名 {entry["hardware"]} 分配（{endpoint}）。', flush=True)


def sweep_orphans(chain: list[str], before: dict) -> None:
    """Final sweep for unnamed assignments left by refused POSTs.

    A failed allocation can materialize on the server several minutes later, so
    one reap after each batch is not enough. This runs once at the end against
    the same baseline, for the GPU tiers this run actually tried.
    """
    tried = {tier for tier in chain if TIERS[tier]['device'] == 'gpu'}
    if not tried:
        return
    try:
        reap_orphan(['colab'], '本次运行', tried, before)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'收尾回收遗留分配失败：{error}', flush=True)


def reclaim_unnamed(cli: list[str], table: dict) -> list[str]:
    """Stop unnamed (`?`) GPU leftovers from a refused allocation POST.

    A refused POST can still materialize a runtime whose response we never see;
    it surfaces as a `?` entry and would otherwise block the clean-server guard
    for several minutes. Named sessions and CPU entries are left untouched.
    """
    reaped = []
    for endpoint, entry in table.items():
        if entry['name'] != '?' or TIERS.get(entry['hardware'], {}).get('device') != 'gpu':
            continue
        subprocess.run([*cli, 'stop', '--session', endpoint], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
        print(f'已回收未命名的 {entry["hardware"]} 遗留分配（{endpoint}）。', flush=True)
        reaped.append(endpoint)
    return reaped


def require_clean_server(before: dict) -> None:
    """Refuse to allocate while another assignment exists.

    An allocation left from an earlier crash is exactly how a detached or
    reconnect attempt starts a second, CPU-only machine. Stop and inspect
    instead of adding to the bill.
    """
    if before:
        endpoints = ', '.join(f'{name}@{endpoint}' for endpoint, name in
                              sorted((endpoint, entry['name']) for endpoint, entry in before.items()))
        raise ValueError(f'Colab 已有活动分配（{endpoints}）；先核实并释放后再运行')


def require_gpu_session(table: dict, name: str, hardware: str) -> str:
    """Return the endpoint of `name` only when it matches the requested hardware.

    `hardware` is the tier's device label: a GPU model name, or `CPU` for the
    CPU fallback. If the CLI silently fell back to a different runtime, abort
    before spending time and quota on it.
    """
    matches = [(endpoint, entry) for endpoint, entry in table.items() if entry['name'] == name]
    if len(matches) != 1:
        raise ValueError(f'无法确认 {name} 的唯一分配（当前 {len(matches)} 个）')
    endpoint, entry = matches[0]
    if entry['hardware'] != hardware:
        raise ValueError(f'{name} 的实际硬件为 {entry["hardware"]}，不是请求的 {hardware}；已中止以免空耗')
    return endpoint


def owned_endpoint(state: Path, name: str) -> str | None:
    try:
        endpoint = json.loads(state.read_bytes()).get(name, {}).get('endpoint')
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return endpoint if isinstance(endpoint, str) and re.fullmatch(r'[A-Za-z0-9._~:-]+', endpoint) else None


def allocation_id(diagnostics: str) -> str | None:
    ids = set(re.findall(r'Request: POST https://colab\.research\.google\.com/tun/m/assign\?nbh=([a-f0-9_]{36})\.{8}(?:&|\s|$)', diagnostics))
    if len(ids) != 1:
        return None
    try:
        return str(uuid.UUID(ids.pop().replace('_', '-')))
    except ValueError:
        return None


def reconcile_allocation(diagnostics: str, gpu: str) -> str | None:
    notebook = allocation_id(diagnostics)
    if notebook is None:
        return None
    cli_path = shutil.which('colab')
    if cli_path is None:
        return None
    with Path(cli_path).open('rb') as cli_file:
        shebang = cli_file.readline(4096).decode(errors='replace').strip()
    interpreter = shebang.removeprefix('#!')
    if not shebang.startswith('#!/') or not Path(interpreter).is_file():
        return None
    # The CLI can recover an uncertain POST by looking up its notebook UUID.
    lookup = '''
import sys, uuid
from colab_cli.client import Assignment
from colab_cli.commands.session import resolve_runtime_options
from colab_cli.common import State
variant, accelerator, shape = resolve_runtime_options(sys.argv[2], None)
assignment = State().client._get_assignment(uuid.UUID(sys.argv[1]), variant, accelerator, shape)
if isinstance(assignment, Assignment):
    print(assignment.endpoint)
'''
    try:
        result = subprocess.run([interpreter, '-c', lookup, notebook, gpu], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=25)
    except subprocess.TimeoutExpired:
        return None
    endpoint = result.stdout.strip()
    return endpoint if result.returncode == 0 and re.fullmatch(r'[A-Za-z0-9._~:-]+', endpoint) else None


def release(cli: list[str], name: str, endpoint: str | None, before: dict) -> None:
    after = session_listing(cli)
    if endpoint is None:
        endpoint = next((key for key, entry in after.items() if entry['name'] == name), None)
    if endpoint is None:
        new = {key: entry for key, entry in after.items() if key not in before}
        # A refused POST can leave an unnamed GPU runtime behind. Reap that
        # leak; a named foreign session still means we cannot verify our state.
        if reclaim_unnamed(cli, new):
            after = session_listing(cli)
            new = {key: entry for key, entry in after.items() if key not in before}
        if new:
            raise ValueError('Colab 有新的未识别会话，无法验证本次分配状态')
        print('Colab 已确认本次没有活动分配。', flush=True)
        return
    if endpoint in before:
        raise ValueError('检测到已有的 Colab 分配，无法确认本次分配状态')
    if endpoint in after:
        for _ in range(2):
            subprocess.run([*cli, 'stop', '--session', endpoint], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=30)
            if endpoint not in session_listing(cli):
                break
        else:
            raise ValueError(f'无法释放本次 Colab 分配。请用专用配置停止会话 {name}，配置文件 {cli[-1]}')
    print(f'Colab 已确认 {name} 的分配已释放。', flush=True)


def colab_issue(text: str) -> str:
    for match, message in (
        (r'failed \(precondition failed\)|TooManyAssignments', '分配被拒绝（会话数、用量或容量限制）'),
        (r'Backend rejected accelerator', '该 GPU 的权限、配额或容量不足'),
        (r'HTTP (502|503|504)', 'Colab 分配服务暂时不可用'),
        (r'RemoteDisconnected|connection aborted|connection reset', 'Colab 连接中断'),
        (r'timed out|Timeout', 'Colab 请求超时'),
        (r'(credentials?|OAuth).*(missing|invalid|fail|expired)|unauthenticated|[\" ](?:401|403)\b',
         'Colab 身份验证或权限失败'),
    ):
        if re.search(match, text, re.IGNORECASE):
            return message
    return 'CLI 返回错误（未收到工作进程错误）'


def terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def verify_live_session(cli: list[str], name: str, gpu: str) -> None:
    """Abort when the allocated GPU session has disappeared.

    The analysis runs inside the Colab kernel, and the worker flushes a
    heartbeat frame every 15 s, so quiet output means a stalled or reclaimed
    runtime. The kernel is busy with the job, so a second `colab exec` cannot
    run; the server assignment is the reliable liveness probe.
    """
    try:
        table = session_listing(cli)
    except ValueError:
        return
    matches = [entry for entry in table.values() if entry['name'] == name]
    if not matches:
        raise ValueError(f'{name} 已从 Colab 会话列表消失，分配可能已被回收')
    if matches[0]['hardware'] != gpu:
        raise ValueError(f'{name} 的硬件变为 {matches[0]["hardware"]}，分配可能已被回收')


def describe_tiers() -> str:
    header = f'{"等级":<5}{"显存":>6}{"并发局面":>10}{"NN 批":>8}{"搜索线程":>10}{"对局/次":>8}'
    rows = [header, '-' * len(header)]
    for name, profile in TIERS.items():
        memory = 'CPU' if profile['device'] == 'cpu' else f'{profile["memory_gb"]}G'
        rows.append(f'{name:<5}{memory:>6}{profile["positions"]:>10}'
                    f'{profile["nn_batch"]:>8}{profile["search_threads"]:>10}'
                    f'{profile["max_games"]:>8}')
    return '\n'.join(rows)


def profile_args(base: argparse.Namespace, explicit: dict, tier_name: str) -> argparse.Namespace:
    """Effective arguments for one tier: preset defaults plus CLI overrides."""
    profile = TIERS[tier_name]
    values = {field: profile[field] for field in PROFILE_FIELDS}
    values.update(explicit)
    return argparse.Namespace(**values)


def checkpoint_key(sgf_sha: str, query: dict, artifacts: dict) -> str:
    """Directory name for a checkpoint, keyed only by what changes the result.

    Threads, NN batch size and device do not change per-position analysis, so a
    game half-done on one tier can be finished on another. The SGF, visits,
    engine and weights do change results and stay in the key. The actual config
    and run identity are recorded per turn in the review provenance.
    """
    identity = {
        'sgfSha256': sgf_sha, 'gameId': query['id'],
        'analyzeTurns': query['analyzeTurns'], 'maxVisits': query['maxVisits'],
        'includeOwnership': query.get('includeOwnership'),
        'overrideSettings': query.get('overrideSettings'),
        'engine': artifacts['engine']['sha256'], 'network': artifacts['network']['sha256'],
    }
    return hashlib.sha256(compact(identity)).hexdigest()


def run_batch(cache: Path, job: dict, games: dict[str, GameCheckpoint], gpu: str, wall: int,
              *, heartbeat_seconds: float = 480) -> None:
    """Run one Colab batch on the accelerator named by `gpu`.

    `gpu` is a tier name; `'CPU'` requests a CPU runtime (no `--gpu` flag) and
    the worker skips all GPU probes.
    """
    cpu = gpu == 'CPU'
    hardware = 'CPU' if cpu else gpu
    name = 'katago-games-' + uuid.uuid4().hex[:16]
    run = cache / 'runs' / name
    run.mkdir(parents=True, mode=0o700)
    state = run / 'colab-state.json'
    cli = ['colab', '--config', str(state)]
    script = run / 'job.py'
    code = Path(__file__).with_name('games_gpu_worker.py').read_text(encoding='utf-8')
    encoded = base64.b64encode(gzip.compress(compact(job), mtime=0)).decode('ascii')
    script.write_text(f'exec(compile({code!r}, "games_gpu_worker.py", "exec"), '
                      f'{{"__name__": "__main__", "JOB_B64": {encoded!r}}})\n', encoding='utf-8')
    cli_version = subprocess.run(['colab', 'version'], stdin=subprocess.DEVNULL, capture_output=True,
                                 check=True, text=True, timeout=15).stdout.strip()
    before = session_listing(cli)
    if reclaim_unnamed(cli, before):
        before = session_listing(cli)
    require_clean_server(before)
    expected = positions(job['queries'])
    runtime_file = run / 'runtime.json'
    runtime = None
    completed = False
    errors = []
    endpoint = None
    received = set()
    pending = bytearray()
    last_frame = time.monotonic()
    last_beat = last_frame
    verified = False

    def handle(line: bytes) -> None:
        nonlocal runtime, completed, last_frame
        prefix = PREFIX.encode()
        if not line.startswith(prefix):
            return
        last_frame = time.monotonic()
        frame, _, payload = line[len(prefix):].partition(b' ')
        data = json.loads(payload)
        if frame == b'RUNTIME':
            if (runtime is not None or data['artifacts'] != job['artifacts']
                    or data['configSha256'] != hashlib.sha256(job['config'].encode()).hexdigest()
                    or data['analysisInputsSha256'] != hashlib.sha256(b''.join(
                        compact(query) + b'\n' for query in job['queries'])).hexdigest()
                    or not re.fullmatch(r'[a-f0-9]{64}', data['engineBinarySha256'])):
                raise ValueError('GPU 运行信息未通过验证')
            runtime = {**data, 'id': name, 'colabCli': cli_version, 'requestedGpu': hardware,
                       'startedAt': now(), 'smUtilization': None}
            atomic_write(runtime_file, json_bytes(runtime))
        elif frame == b'RESULT':
            if runtime is None:
                raise ValueError('在验证 GPU 运行信息前收到结果')
            key = result_key(data, expected)
            games[key[0]].record(key, data, name)
            received.add(key)
            if len(received) % 10 == 0:
                print(f'Colab 已保存 {len(received)}/{len(expected)} 局面。', flush=True)
        elif frame == b'SM' and runtime is not None:
            runtime['smUtilization'] = data
            atomic_write(runtime_file, json_bytes(runtime))
            mean = data['meanPercent']
            count = len(data['samples'])
            if mean is None:
                print('Colab 没有可用的 nvidia-smi SM 样本。', flush=True)
            else:
                print(f'Colab SM 平均 {mean:.1f}%（{count} 个样本，目标约 80%）。', flush=True)
        elif frame == b'DONE':
            completed = data is True
        elif frame == b'ERROR':
            errors.append(str(data))
        elif frame == b'INFO':
            print(f'Colab {data}', flush=True)

    print(f'Colab 正在申请单台 {hardware}（{name}，总时限 {wall} 秒）。', flush=True)
    command = [*cli, '--logtostderr', 'run', '--session', name]
    if not cpu:
        command += ['--gpu', gpu]
    # No CLI-level silence timeout: long downloads and slow search batches can
    # pause output briefly. The wall deadline below and the heartbeat liveness
    # check bound the run instead.
    command += ['--timeout', '0', str(script)]
    with tempfile.TemporaryFile() as diagnostics:
        try:
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=diagnostics, start_new_session=True) as process, \
                    selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                deadline = time.monotonic() + wall
                assigned_at = None
                try:
                    while time.monotonic() < deadline:
                        if endpoint is None:
                            endpoint = owned_endpoint(state, name)
                        if endpoint is not None and not verified:
                            table = session_listing(cli)
                            if any(entry['name'] == name for entry in table.values()):
                                require_gpu_session(table, name, hardware)
                                verified = True
                            else:
                                assigned_at = assigned_at or time.monotonic()
                                if time.monotonic() - assigned_at > 20:
                                    raise ValueError(f'{name} 分配后未出现在 Colab 会话列表，已中止')
                        now_mono = time.monotonic()
                        if now_mono - last_frame > heartbeat_seconds and now_mono - last_beat > heartbeat_seconds:
                            last_beat = now_mono
                            verify_live_session(cli, name, hardware)
                            last_frame = now_mono
                        if not selector.select(timeout=0.25):
                            continue
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            if pending:
                                handle(bytes(pending))
                            break
                        pending.extend(chunk)
                        while (end := pending.find(b'\n')) >= 0:
                            handle(bytes(pending[:end]))
                            del pending[:end + 1]
                    else:
                        raise ValueError(f'Colab 达到总时限（{wall} 秒）')
                    code = process.wait(timeout=max(1, deadline - time.monotonic()))
                finally:
                    if endpoint is None:
                        endpoint = owned_endpoint(state, name)
                    terminate(process)
        finally:
            diagnostics.seek(0)
            log = diagnostics.read().decode(errors='replace')
            endpoint = endpoint or owned_endpoint(state, name) or (
                None if cpu else reconcile_allocation(log, gpu))
            release(cli, name, endpoint, before)
            reap_orphan(cli, name, {hardware}, before)
        if code or not completed or received != expected:
            reason = '\n'.join(errors) or colab_issue(log)
            raise ValueError(f'Colab 未完成，已保存 {len(received)}/{len(expected)} 局面。{reason}')


def bounded(minimum: int, maximum: int):
    def parse(text: str) -> int:
        value = int(text)
        if not minimum <= value <= maximum:
            raise argparse.ArgumentTypeError(f'应在 {minimum} 到 {maximum} 之间')
        return value
    return parse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, default=ROOT / 'content/Games/data/index.json')
    parser.add_argument('--sgf2gif', type=Path, default=DEFAULT_CACHE / 'sgf2gif')
    parser.add_argument('--cache', type=Path, default=DEFAULT_CACHE)
    parser.add_argument('--resolve', action='store_true', help='查询官方发行版和网络')
    parser.add_argument('--verify-artifacts', action='store_true', help='本机下载并校验官方文件')
    parser.add_argument('--prepare', action='store_true', help='验证并保存请求')
    parser.add_argument('--no-publish', action='store_true', help='保存完整检查点供复用')
    parser.add_argument('--ids', nargs='+', help='只分析这些 pending 对局（OGS 编号或野狐 chessid 字符串）')
    parser.add_argument('--list-tiers', action='store_true', help='列出 GPU 等级与并行预设')
    parser.add_argument('--tier', choices=tuple(TIERS), help='起始等级；GPU 不可用时逐级降级至 CPU')
    parser.add_argument('--max-games', type=bounded(1, 8), help='本次分析的对局数（默认随等级）')
    parser.add_argument('--gpu', choices=tuple(TIERS), help='同 --tier')
    parser.add_argument('--visits', type=bounded(1, 10000), help='访问次数（默认随等级，CPU 为 200）')
    parser.add_argument('--positions', type=bounded(1, 128), help='并发局面（默认随等级）')
    parser.add_argument('--search-threads', type=bounded(1, 4), help='搜索线程（默认随等级）')
    parser.add_argument('--nn-batch', type=bounded(1, 128), help='NN 批大小（默认随等级，CPU 忽略）')
    parser.add_argument('--analysis-seconds', type=bounded(10, 7200), help='引擎时长（默认随等级）')
    parser.add_argument('--wall-seconds', type=bounded(60, 7200), help='总时限（默认随等级）')
    parser.add_argument('--heartbeat-seconds', default=480, type=bounded(60, 3600),
                        help='无输出时给内核心跳的间隔')
    parser.add_argument('--attempts', default=3, type=bounded(1, 10),
                        help='同一等级内连接中断时的重试次数（从检查点续跑）')
    parser.add_argument('--no-degrade', action='store_true', help='只用起始等级，不降级')
    parser.add_argument('--allow-cpu', action='store_true',
                        help='允许在 GPU 都分配不到时最后降到 CPU（很慢，仅供应急）')
    args = parser.parse_args()
    if args.list_tiers:
        print(describe_tiers(), flush=True)
        return
    explicit = {field: getattr(args, field, None) for field in PROFILE_FIELDS
                if field != 'device' and getattr(args, field, None) is not None}
    start = args.tier or args.gpu or 'T4'
    resolve_profile(start, None)  # validate the name early
    cache = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    if not args.resolve:
        index_path = args.index.resolve()
        try:
            items = read_index(index_path.read_bytes())['games']
        except FileNotFoundError as error:
            raise ValueError(f'等待 Games 索引 {index_path}') from error
        pending = [item for item in items if item['status'] == 'pending']
        if args.ids:
            wanted = {str(value) for value in args.ids}
            pending = [item for item in pending if str(item['id']) in wanted]
            if wanted != {str(item['id']) for item in pending}:
                raise ValueError('--ids 包含未知或已就绪的对局')
        items = pending[:explicit.get('max_games') or TIERS[start]['max_games']]
        if not items:
            print('没有待分析对局。')
            return
        executable = args.sgf2gif.resolve()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f'找不到可执行的 sgf2gif：{executable}')
    with exclusive(cache / 'batch.lock'):
        if args.resolve:
            artifacts = {'engine': resolve_engine('gpu'), 'network': resolve_network()}
            print(json_bytes(artifacts).decode().rstrip(), flush=True)
            return
        run_games(args, cache, index_path, executable, items, explicit,
                  degrade_chain(start, allow_cpu=args.allow_cpu) if not args.no_degrade else [start])


def run_games(args: argparse.Namespace, cache: Path, index_path: Path, executable: Path,
              items: list[dict], explicit: dict, chain: list[str]) -> None:
    network = resolve_network()
    # Queries depend on the tier's visit count, which usually matches across
    # tiers; the CPU preset caps it, so prepare lazily per tier.
    queries_by_id: dict[int | str, tuple[str, dict]] = {}
    shas: dict[int | str, str] = {}

    def query_for(item: dict, visits: int) -> dict:
        if item['id'] in queries_by_id and queries_by_id[item['id']][1]['maxVisits'] == visits:
            return queries_by_id[item['id']][1]
        sgf = index_path.parent / item['sgf']
        sha = shas.setdefault(item['id'], file_sha256(sgf))
        if item.get('sgfSha256', sha) != sha:
            raise ValueError(f'{sgf.name} 与索引中的 SHA-256 不匹配')
        query = prepare_query(executable, sgf, item['id'], visits)
        if file_sha256(sgf) != sha:
            raise ValueError(f'{sgf.name} 在准备过程中已更改')
        queries_by_id[item['id']] = (sha, query)
        print(f'{sgf.name} 共 {len(query["moves"]) + 1} 局面（{visits} visits）。', flush=True)
        return query

    if args.prepare:
        visits = profile_args(args, explicit, chain[0]).visits
        for item in items:
            query_for(item, visits)
        return
    reclaim_unnamed(['colab'], session_listing(['colab']))
    baseline = session_listing(['colab'])
    failure = None
    published: set[int] = set()
    games: dict[str, GameCheckpoint] = {}
    config = ''

    def publish_complete() -> None:
        for item in items:
            if item['id'] in published:
                continue
            game = games[str(item['id'])]
            if game.results.keys() != game.expected:
                continue
            review = export_review(executable, index_path, item, game, cache, config)
            atomic_write(game.path / 'review.json', review)
            if not args.no_publish:
                publish(index_path, item, game.sgf_sha, review)
                print(f'已发布 {item["review"]}。', flush=True)
            published.add(item['id'])

    for tier_name in chain:
        tier_args = profile_args(args, explicit, tier_name)
        device = tier_args.device
        artifacts = {'engine': resolve_engine(device), 'network': network}
        config = config_text(tier_args, device)
        games = {}
        for item in items:
            query = query_for(item, tier_args.visits)
            sha = shas[item['id']]
            manifest = {'sgfSha256': sha, 'query': query, 'artifacts': artifacts, 'config': config}
            key = checkpoint_key(sha, query, artifacts)
            path = cache / 'games' / query['id'] / key
            game = GameCheckpoint(path, query, sha)
            games[query['id']] = game
            if not (path / 'prepared.json').exists():
                atomic_write(path / 'prepared.json', json_bytes(manifest))
            print(f'{query["id"]}.sgf（{tier_name}）共 {len(game.expected)} 局面，已保存 '
                  f'{len(game.results)}。', flush=True)
        expected_total = sum(len(game.expected) for game in games.values())
        next_tier = False
        for attempt in range(1, args.attempts + 1):
            done = {key for game in games.values() for key in game.results}
            queries = incomplete_queries([game.query for game in games.values()], done)
            if not queries:
                failure = None
                break
            job = {'artifacts': artifacts, 'config': config, 'queries': queries,
                   'seconds': tier_args.analysis_seconds, 'device': device}
            print(f'使用等级 {tier_name}（设备 {device}，第 {attempt}/{args.attempts} 次）。', flush=True)
            try:
                run_batch(cache, job, games, tier_name, tier_args.wall_seconds,
                          heartbeat_seconds=args.heartbeat_seconds)
            except (ValueError, subprocess.SubprocessError) as error:
                failure = error
                progressed = sum(len(game.results) for game in games.values()) > len(done)
                publish_complete()
                action = recover_action(str(error), attempt=attempt, attempts=args.attempts,
                                        progressed=progressed, last_tier=tier_name == chain[-1])
                if action == 'retry':
                    print(f'等级 {tier_name} 中断，已保存进度，将继续重试：{error}', flush=True)
                    continue
                if action == 'degrade':
                    print(f'等级 {tier_name} 分配失败，降级重试：{error}', flush=True)
                    next_tier = True
                break
            failure = None
            publish_complete()
            break
        if sum(len(game.results) for game in games.values()) == expected_total:
            publish_complete()
            break
        if not next_tier:
            break
    sweep_orphans(chain, baseline)
    if failure is not None:
        hint = '' if 'CPU' in chain else '若确需 GPU 不可用时继续，可加 --allow-cpu。'
        raise ValueError(f'{failure}\n{hint}'.rstrip())


if __name__ == '__main__':
    def handle_term(_number, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_term)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('Games GPU 已中断。')
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f'Games GPU 错误：{error}')
