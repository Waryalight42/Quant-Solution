"""Private executable boundary. No document controls an import or a callable."""

import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path


def _windows_limit(size):
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [
            ("process_time", c.c_longlong),
            ("job_time", c.c_longlong),
            ("flags", w.DWORD),
            ("minimum", c.c_size_t),
            ("maximum", c.c_size_t),
            ("active", w.DWORD),
            ("affinity", c.c_size_t),
            ("priority", w.DWORD),
            ("schedule", w.DWORD),
        ]

    class Extended(c.Structure):
        _fields_ = [
            ("basic", Basic),
            ("io", c.c_ulonglong * 6),
            ("process_bytes", c.c_size_t),
            ("job_bytes", c.c_size_t),
            ("peak_process", c.c_size_t),
            ("peak_job", c.c_size_t),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = [c.c_void_p, w.LPCWSTR]
    create.restype = w.HANDLE
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = [w.HANDLE, w.HANDLE]
    assign.restype = w.BOOL
    configure = kernel.SetInformationJobObject
    configure.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    configure.restype = w.BOOL
    handle = create(None, None)
    info = Extended()
    # PROCESS_MEMORY and ACTIVE_PROCESS. Keep this job alive until process exit.
    info.basic.flags = 0x100 | 0x8
    info.basic.active = 1
    info.process_bytes = size
    if (
        not handle
        or not configure(handle, 9, c.byref(info), c.sizeof(info))
        or not assign(handle, -1)
    ):
        raise OSError("Job limit unavailable")


def _cap(memory):
    size = memory * 1024 * 1024
    if os.name == "nt":
        _windows_limit(size)
    else:
        from importlib import import_module

        resource = import_module("resource")

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        size = size if hard == resource.RLIM_INFINITY else min(size, hard)
        resource.setrlimit(resource.RLIMIT_AS, (size, size))


def _offline(event, args):
    if event in {
        "socket.connect",
        "socket.sendto",
        "socket.sendmsg",
        "socket.getaddrinfo",
        "socket.bind",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
    }:
        raise PermissionError("Offline worker")


def _execute(header, data):
    from dataclasses import asdict

    from quant_solution.documents.base import Refused, Unavailable

    if header["operation"] == "symbolic":
        try:
            from quant_solution.verification.symbolic import verify

            return verify(**header["settings"])
        except ImportError:
            return {"failure": "unavailable"}
        except (ValueError, ArithmeticError, TypeError, RecursionError):
            return {"failure": "refused"}

    if header["operation"] == "positions":
        try:
            from quant_solution.documents.positions import analyze

            return analyze(data, **header["settings"])
        except (Unavailable, ImportError):
            return {"failure": "unavailable"}
        except (Refused, ValueError, TypeError, LookupError, OverflowError):
            return {"failure": "refused"}

    if header["operation"] == "extract":
        from quant_solution.documents.engines import extract

        try:
            return asdict(extract(data, **header["settings"]))
        except (Unavailable, ImportError):
            return {"failure": "unavailable"}
        except (Refused, ValueError, TypeError, LookupError, OverflowError, RecursionError):
            return {"failure": "refused"}
    return {"failure": "refused"}


def _process():
    from quant_solution.infrastructure.isolated import MAX_INPUT, MAX_OUTPUT

    header = json.loads(sys.stdin.buffer.readline(16386))
    try:
        _cap(header["memory"])
    except (OSError, AttributeError, ImportError, ValueError):
        return b'{"failure":"limit"}'
    sys.addaudithook(_offline)
    data = sys.stdin.buffer.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        return b'{"failure":"oversize"}'
    with open(os.devnull, "w") as sink, redirect_stdout(sink):
        out = json.dumps(_execute(header, data), ensure_ascii=False, allow_nan=False).encode()
    return out if len(out) <= MAX_OUTPUT else b'{"failure":"oversize"}'


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        response = _process()
    except MemoryError:
        response = b'{"failure":"memory"}'
    except Exception:  # noqa: BLE001 - suppress arbitrary backend tracebacks at the worker boundary
        response = b'{"failure":"worker"}'
    sys.stdout.buffer.write(response)
