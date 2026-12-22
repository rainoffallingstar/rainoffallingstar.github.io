"""KataGo worker embedded in the one-shot Colab script."""

from __future__ import annotations

import base64
from collections.abc import Iterable
import ctypes
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import site
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
import zipfile

PREFIX = 'GAMES_GPU '
READY = 'Started, ready to begin handling requests'
# KataGo's official Linux build targets CUDA 12.8 / cuDNN 9.8. A Colab image
# that has moved to CUDA 13 only ships libcublas.so.13 / libnvrtc.so.13, so the
# CUDA 12 runtime libraries are installed alongside cuDNN when the bundled
# libraries cannot satisfy `ldd`.
CUDNN_PATH = 'nvidia-cudnn-cu12==9.8.0.87'
CUDA_PACKAGES = (
    CUDNN_PATH,
    'nvidia-cublas-cu12==12.8.4.1',
    'nvidia-cuda-nvrtc-cu12==12.8.93',
    'nvidia-cuda-runtime-cu12==12.8.90',
)
OUTPUT_LOCK = threading.Lock()


def compact(value: object) -> bytes:
    return json.dumps(value, separators=(',', ':'), sort_keys=True, allow_nan=False).encode('utf-8')


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def github_token() -> str | None:
    """Return a GitHub token for API requests, preferring GITHUB_PAT.

    The unauthenticated GitHub API allows 60 requests per hour per IP, which the
    resolver can exhaust; a token raises that to 5,000. GH_TOKEN is also read.
    """
    for name in ('GITHUB_PAT', 'GH_TOKEN'):
        value = os.environ.get(name, '').strip()
        if value:
            return value
    return None


def open_url(url: str):
    headers = {'User-Agent': 'Mozilla/5.0 (KataGo Games GPU Review)'}
    token = github_token()
    if token and urlparse(url).hostname == 'api.github.com':
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(request, timeout=30)


def download_verified(artifact: dict, path: Path) -> None:
    def valid(file: Path) -> bool:
        return (file.is_file() and file.stat().st_size == artifact['size']
                and file_sha256(file) == artifact['sha256'])

    if valid(path):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            with open_url(artifact['url']) as incoming:
                left = artifact['size']
                while block := incoming.read(min(1024 * 1024, left + 1)):
                    left -= len(block)
                    if left < 0:
                        break
                    out.write(block)
            out.close()
            if left or not valid(temporary):
                raise ValueError(f'SHA-256/size mismatch for {path.name}')
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def summarize_sm(samples: Iterable[tuple[float, str]], start: float, end: float) -> dict:
    values = []
    for stamp, line in samples:
        # dmon -s u columns start with GPU index, then SM utilization percentage.
        fields = line.split()
        if start + 1 <= stamp <= end and len(fields) >= 2 and fields[0] == '0' and fields[1].isdigit():
            value = int(fields[1])
            if value <= 100:
                values.append(value)
    return {'samples': values, 'meanPercent': round(sum(values) / len(values), 1) if values else None,
            'targetPercent': 80}


def emit(kind: str, data: object) -> None:
    message = PREFIX + kind + ' ' + compact(data).decode('utf-8') + '\n'
    with OUTPUT_LOCK:
        sys.stdout.write(message)
        sys.stdout.flush()


def command(args: list[str], env: dict | None = None, limit: int = 20, cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=limit)
    if result.returncode:
        raise RuntimeError(f'{Path(args[0]).name} exited {result.returncode}: {result.stderr[-1500:]}')
    return result.stdout.strip()


def cuda_environment(engine: Path, work: Path) -> tuple[dict, str, int]:
    base = os.environ.copy()
    bundled = [*([engine.parent.parent / 'lib'] if engine.parent.name == 'bin' else []),
               *(p for site_dir in site.getsitepackages() for p in
                 sorted(Path(site_dir).glob('nvidia/*/lib')) if p.is_dir()),
               *sorted(Path('/usr/local/cuda').glob('targets/*/lib')),
               Path('/usr/local/cuda/lib64')]

    def probe(paths: list[Path]) -> tuple[dict, str, int] | None:
        env = {**base, 'LD_LIBRARY_PATH': ':'.join([*(str(p) for p in paths),
                                                    *filter(None, [base.get('LD_LIBRARY_PATH')])])}
        libraries = command(['ldd', str(engine)], env)
        if 'not found' in libraries:
            return None
        probe_code = ('import ctypes; lib = ctypes.CDLL("libcudnn.so.9"); '
                      'lib.cudnnGetVersion.restype = ctypes.c_size_t; print(lib.cudnnGetVersion())')
        try:
            version = int(command([sys.executable, '-c', probe_code], env))
        except RuntimeError:
            return None
        return (env, libraries, version) if version >= 90800 else None

    resolved = probe(bundled)
    if resolved is None:
        target = work / 'cuda-dependencies'
        emit('INFO', 'Installing pinned CUDA 12 / cuDNN 9.8 wheels')
        command([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-deps',
                 '--target', str(target), *CUDA_PACKAGES], limit=300)
        pinned = sorted(target.glob('nvidia/*/lib'))
        resolved = probe([*pinned, *bundled])
    if resolved is None:
        raise RuntimeError('KataGo CUDA libraries are unavailable or cuDNN is older than 9.8')
    return resolved


def analyze(job: dict, work: Path) -> None:
    gpu = job.get('device', 'gpu') != 'cpu'
    hardware = command(['nvidia-smi', '-i', '0', '--query-gpu=name,driver_version,memory.total',
                        '--format=csv,noheader,nounits']) if gpu else 'CPU'
    emit('INFO', hardware)
    archive, model, engine = (work / name for name in ('katago.zip', 'model.bin.gz', 'katago'))
    for artifact, path in [(job['artifacts']['engine'], archive), (job['artifacts']['network'], model)]:
        emit('INFO', f'Downloading and checking {artifact["name"]}')
        download_verified(artifact, path)
    with zipfile.ZipFile(archive) as zip_file, zip_file.open('katago') as src, engine.open('wb') as out:
        shutil.copyfileobj(src, out)
    engine.chmod(0o700)
    with engine.open('rb') as binary:
        binary.seek(8)
        bundled = binary.read(3) == b'AI\x02'
    if bundled:
        command([str(engine), '--appimage-extract'], limit=60, cwd=work)
        engine = work / 'squashfs-root/usr/bin/katago'
    if gpu:
        env, libraries, cudnn = cuda_environment(engine, work)
    else:
        env, libraries, cudnn = os.environ.copy(), '', None
        # An extracted AppImage keeps its shared libraries in ../lib; the CUDA
        # path adds them already, but the Eigen (CPU) build needs the same
        # LD_LIBRARY_PATH or it fails on bundled deps such as libzip.so.4.
        if engine.parent.name == 'bin':
            bundled_lib = engine.parent.parent / 'lib'
            env['LD_LIBRARY_PATH'] = ':'.join(
                [str(bundled_lib), *filter(None, [env.get('LD_LIBRARY_PATH')])])
        libraries = command(['ldd', str(engine)], env)
        if 'not found' in libraries:
            raise RuntimeError(f'KataGo CPU libraries are unavailable: {libraries}')
    version = command([str(engine), 'version'], env)
    if job['artifacts']['engine']['name'].split('-', 2)[1].removeprefix('v') not in version:
        raise ValueError('KataGo version does not match the official release')
    config = work / 'analysis.cfg'
    config.write_text(job['config'], encoding='utf-8')
    queries = work / 'queries.jsonl'
    with queries.open('wb') as out:
        for query in job['queries']:
            out.write(compact(query) + b'\n')
    emit('RUNTIME', {
        'gpu': hardware, 'version': version, 'engineBinarySha256': file_sha256(engine),
        'configSha256': file_sha256(config), 'analysisInputsSha256': file_sha256(queries),
        'cudnnVersion': cudnn, 'linkedLibraries': libraries, 'device': job.get('device', 'gpu'),
        'artifacts': job['artifacts'],
    })

    samples, ready, errors = [], [], []
    with queries.open() as incoming, subprocess.Popen(
        ['nvidia-smi', 'dmon', '-s', 'u', '-i', '0', '-d', '1'] if gpu else
        [sys.executable, '-c', 'import time\nwhile True: time.sleep(1)'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    ) as dmon, subprocess.Popen(
        ['timeout', '--kill-after=5s', str(job['seconds']), str(engine), 'analysis',
         '-config', str(config), '-model', str(model)],
        cwd=work, env=env, stdin=incoming, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding='utf-8',
    ) as process:
        def read_telemetry() -> None:
            for line in dmon.stdout:
                samples.append((time.monotonic(), line))

        def read_engine_log() -> None:
            for line in process.stderr:
                if READY in line:
                    ready.append(time.monotonic())
                errors.append(line.rstrip())
                del errors[:-40]

        telemetry = threading.Thread(target=read_telemetry, daemon=True)
        diagnostics = threading.Thread(target=read_engine_log, daemon=True)
        telemetry.start()
        diagnostics.start()
        try:
            for line in process.stdout:
                try:
                    result = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError('KataGo produced invalid JSONL') from error
                emit('RESULT', result)
            code = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
            dmon.terminate()
            telemetry.join(timeout=3)
            diagnostics.join(timeout=3)
            report = summarize_sm(samples, ready[0] if ready else float('inf'), time.monotonic())
            report['seconds'] = round(time.monotonic() - ready[0], 1) if ready else None
            emit('SM', report)
        if code:
            raise RuntimeError(f'KataGo exited {code}\n' + '\n'.join(errors[-20:]))
    emit('DONE', True)


def main(encoded_job: str) -> None:
    job = json.loads(gzip.decompress(base64.b64decode(encoded_job)))
    finished = threading.Event()

    def heartbeat() -> None:
        while not finished.wait(15):
            emit('HEARTBEAT', None)

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix='games-gpu-') as name:
            analyze(job, Path(name))
    except urllib.error.HTTPError as error:
        emit('ERROR', f'Official download returned HTTP {error.code}')
        sys.exit(1)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        emit('ERROR', str(error))
        sys.exit(1)
    finally:
        finished.set()


if __name__ == '__main__':
    main(globals()['JOB_B64'])
