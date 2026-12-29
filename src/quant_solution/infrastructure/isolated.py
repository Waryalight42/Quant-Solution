"""Single-use child for CPU-heavy parsing. Resource limits are not a sandbox."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ..project import encode

MAX_INPUT = 16 * 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024


class WorkerError(RuntimeError):
    """No caller-controlled content in exception messages."""


def run(
    operation: str,
    settings: dict,
    payload: bytes,
    *,
    timeout: float = 20,
    memory_mb: int = 384,
    language_data: bytes | None = None,
) -> dict:
    if not isinstance(payload, bytes) or len(payload) > MAX_INPUT:
        raise ValueError("Input too large")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise ValueError("Invalid timeout")
    if type(memory_mb) is not int or not 64 <= memory_mb <= 512:
        raise ValueError("Invalid memory cap")

    cmd = [sys.executable, "-I", "-B", "-X", "utf8"]
    if sys.flags.no_site:
        cmd.append("-S")
    cmd.append(str(Path(__file__).with_name("_worker.py").resolve()))
    try:
        with TemporaryDirectory() as tmp:
            if language_data is not None:
                if type(language_data) is not bytes or not 0 < len(language_data) <= MAX_INPUT:
                    raise ValueError("Invalid language data")
                (Path(tmp) / "eng.traineddata").write_bytes(language_data)
                settings = {**settings, "tessdata": tmp}
            header = encode(
                {"operation": operation, "settings": settings, "memory": memory_mb}
            ).encode()
            if len(header) > 16384:
                raise ValueError("Options too long")
            env = {
                k: os.environ[k]
                for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
                if k in os.environ
            }
            env.update(
                TMP=tmp,
                TEMP=tmp,
                TMPDIR=tmp,
                HOME=tmp,
                USERPROFILE=tmp,
                OMP_THREAD_LIMIT="1",
                OMP_NUM_THREADS="1",
                OPENBLAS_NUM_THREADS="1",
                MKL_NUM_THREADS="1",
                BLIS_NUM_THREADS="1",
            )
            result = subprocess.run(
                cmd,
                input=header + b"\n" + payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                cwd=tmp,
                env=env,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except subprocess.TimeoutExpired:
        raise WorkerError("deadline") from None
    except OSError:
        raise WorkerError("unavailable") from None
    if result.returncode or not 1 <= len(result.stdout) <= MAX_OUTPUT:
        raise WorkerError("worker failure")
    try:
        response = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise WorkerError("invalid worker response") from None
    if not isinstance(response, dict):
        raise WorkerError("invalid worker response")
    if "failure" in response:
        reason = response["failure"]
        raise WorkerError(
            reason
            if reason in ("unavailable", "refused", "memory", "oversize", "limit")
            else "worker failure"
        )
    return response
