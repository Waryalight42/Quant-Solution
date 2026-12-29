"""Check a local wheel and sdist against a reviewed source snapshot without extraction."""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import re
import stat
import tarfile
import tomllib
import zipfile
from email.parser import BytesHeaderParser
from pathlib import Path

_PACKAGE = "quant_solution"
_MAX_MEMBER = 8 * 1024**2
_MAX_TOTAL = 32 * 1024**2
_MAX_FILES = 2048
_ROOT = {
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "THIRD_PARTY.yml",
    "pyproject.toml",
    "uv.lock",
    "MANIFEST.in",
}
_SCOPES = {
    "src/quant_solution": r"(?:[a-z][a-z0-9_]*/)*[a-z_][a-z0-9_]*\.py",
    "tests": r"test_[a-z0-9_]+\.py",
    "examples": r"[a-z][a-z0-9_]*\.py",
    "tools": r"[a-z][a-z0-9_]*\.py",
    "docs": r"[a-z][a-z0-9_-]*\.(?:md|csv)",
    "profiles": r"(?:rapid-v6|build)\.txt",
}
_EGG = "src/quant_solution.egg-info/"
_GENERATED = {"setup.cfg", "PKG-INFO"} | {
    _EGG + name
    for name in (
        "PKG-INFO",
        "dependency_links.txt",
        "entry_points.txt",
        "requires.txt",
        "top_level.txt",
        "SOURCES.txt",
    )
}
_DIST = {
    "METADATA",
    "WHEEL",
    "entry_points.txt",
    "top_level.txt",
    "RECORD",
    "licenses/THIRD_PARTY.yml",
}
# Heuristics for accidental disclosure, supplemental to human review.
_RESTRICTED = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|pypi-)[a-zA-Z0-9_-]{20,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\b(?i:(?:api[-_]?key|password|secret|access_token)\b['\"]?\s*[:=]\s*['\"][^'\"\r\n]{1,}['\"])"
    r"|\b(?i:(?:token)\b['\"]?\s*[:=]\s*['\"][A-Za-z0-9_+=/-]{16,}['\"])"
    r"|\b(?i:bearer[ \t]+[A-Za-z0-9_.=/-]{12,})"
    r"|(?i:https?://[^/\s@]+:[^/\s@]+@)"
    r"|\b[A-Za-z]:[\\/]|/(?:Users|home)/[^/\s]+/|\x00"
)


class Refused(ValueError):
    """A constant reason suitable for CLI output, with no artifact text or local paths."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def _screen(name: str, data: bytes) -> None:
    text = data.decode("utf-8")
    if name == "tests/test_queries.py":
        # The transport regression intentionally supplies a nonempty example parameter.
        text = text.replace("api_key" + '="demonstration"', "")
        text = text.replace("Bearer " + "demonstration", "")
    if name == "tests/test_protocols.py":
        text = text.replace('"secret"' + ': "hidden"', "")
    _require(not _RESTRICTED.search(text), "Possible credential, binary data or local path")


def _direct(path: Path) -> None:
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise Refused("Indirect local path")


def _read(path: Path, maximum: int = _MAX_MEMBER) -> bytes:
    _direct(path)
    _require(path.is_file() and path.stat().st_size <= maximum, "Missing or oversized input")
    data = path.read_bytes()
    _require(len(data) <= maximum, "Input grew during audit")
    return data


def _inventory(root: Path) -> dict[str, bytes]:
    files = {name: _read(root / name) for name in _ROOT if (root / name).exists()}
    for folder, rule in _SCOPES.items():
        directory = root / folder
        _direct(directory)
        for path in directory.rglob("*"):
            _direct(path)
            relative = path.relative_to(directory).as_posix()
            if path.is_file() and re.fullmatch(rule, relative):
                files[folder + "/" + relative] = _read(path)
    _require(
        {
            "pyproject.toml",
            "README.md",
            "uv.lock",
            "THIRD_PARTY.yml",
            "src/quant_solution/__init__.py",
        }
        <= files.keys(),
        "Incomplete reviewed source",
    )
    _require(bool(files["THIRD_PARTY.yml"].strip()), "Empty third-party notice")
    return files


def _record(files: dict[str, bytes], record: str) -> None:
    rows = csv.reader(io.StringIO(files[record].decode("utf-8"), newline=""), strict=True)
    seen: set[str] = set()
    for row in rows:
        _require(len(row) == 3, "Invalid RECORD row")
        path, digest, size = row
        _require(path in files and path not in seen, "Unexpected or duplicate RECORD entry")
        seen.add(path)
        if path == record:
            _require(digest == size == "", "Invalid RECORD self-reference")
        else:
            data = files[path]
            sha = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            _require((digest, size) == ("sha256=" + sha, str(len(data))), "RECORD mismatch")
    _require(seen == files.keys(), "Incomplete RECORD")


def _wheel(blob: bytes, info: str, expected: dict[str, bytes]) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    allowed = expected.keys() | {info + key for key in _DIST}
    remaining = _MAX_TOTAL
    with zipfile.ZipFile(io.BytesIO(blob)) as wheel:
        _require(
            len(wheel.infolist()) <= _MAX_FILES and not wheel.comment, "Unexpected ZIP metadata"
        )
        for item in wheel.infolist():
            name = item.orig_filename
            _require(name in allowed and name not in files, "Unreviewed or duplicate wheel path")
            _require(
                stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                and not item.flag_bits & 1
                and not item.comment
                and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                "Unexpected wheel member type",
            )
            _require(item.file_size <= min(remaining, _MAX_MEMBER), "Oversized wheel member")
            data = wheel.read(item)
            _require(len(data) == item.file_size, "Truncated wheel member")
            remaining -= len(data)
            _screen(name, data)
            files[name] = data
    _require(files.keys() == allowed, "Incomplete wheel")
    _record(files, info + "RECORD")
    _require(all(files[k] == v for k, v in expected.items()), "Wheel source or notice mismatch")
    return files


def _sdist(blob: bytes, prefix: str, expected: dict[str, bytes]) -> dict[str, bytes]:
    # Bound the entire expanded gzip stream, including tar padding and extended headers.
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        raw = stream.read(_MAX_TOTAL + 1)
    _require(len(raw) <= _MAX_TOTAL, "Oversized sdist")
    allowed = expected.keys() | _GENERATED
    parents = {prefix.rstrip("/")}
    for key in allowed:
        parts = key.split("/")
        parents.update(prefix + "/".join(parts[:i]) for i in range(1, len(parts)))
    seen: set[str] = set()
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            _require(
                item.name not in seen and len(seen) < _MAX_FILES,
                "Duplicate or excessive tar members",
            )
            seen.add(item.name)
            if item.isdir():
                _require(item.name in parents, "Unreviewed sdist directory")
                continue
            key = item.name.removeprefix(prefix)
            _require(
                item.name.startswith(prefix)
                and key in allowed
                and not item.linkname
                and item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                and 0 <= item.size <= _MAX_MEMBER,
                "Unsafe or unreviewed sdist member",
            )
            reader = archive.extractfile(item)
            if reader is None:
                raise Refused("Unreadable tar member")
            with reader:
                data = reader.read()
            _require(len(data) == item.size, "Truncated tar member")
            _screen(key, data)
            files[key] = data
    _require(all(files.get(k) == v for k, v in expected.items()), "Sdist source or notice mismatch")
    _require("PKG-INFO" in files, "Missing sdist metadata")
    return files


def _metadata(blob: bytes, version: str) -> None:
    headers = BytesHeaderParser().parsebytes(blob)
    _require(
        headers.get_all("Name") == ["quant-solution"]
        and headers.get_all("Version") == [version]
        and sorted(headers.get_all("License-File", [])) == ["LICENSE", "THIRD_PARTY.yml"]
        and "License" not in headers
        and headers.get_all("License-Expression") == ["Apache-2.0"],
        "Unexpected package metadata or license",
    )


def _generated(
    packaged: dict[str, bytes], info: str, tree: dict[str, bytes], project: dict
) -> None:
    headers = BytesHeaderParser().parsebytes(packaged[info + "WHEEL"])
    _require(
        headers.get_all("Tag") == ["py3-none-any"]
        and headers.get_all("Root-Is-Purelib") == ["true"],
        "Unexpected wheel platform or layout",
    )
    scripts = project.get("scripts", {})
    expected = (
        ["[console_scripts]"] + [f"{k} = {v}" for k, v in sorted(scripts.items())]
        if scripts
        else []
    )
    for files, folder in ((packaged, info), (tree, _EGG)):
        if folder + "entry_points.txt" in files:
            entries = files[folder + "entry_points.txt"].decode().strip().splitlines()
            _require(entries == expected, "Console scripts differ from reviewed project")
        if folder + "top_level.txt" in files:
            _require(
                files[folder + "top_level.txt"].strip() == _PACKAGE.encode(),
                "Unexpected import name",
            )
    if "setup.cfg" in tree:
        settings = tree["setup.cfg"].decode().split()
        _require(
            settings == ["[egg_info]", "tag_build", "=", "tag_date", "=", "0"],
            "Unreviewed build configuration",
        )
    if _EGG + "PKG-INFO" in tree:
        _metadata(tree[_EGG + "PKG-INFO"], project["version"])
    if _EGG + "SOURCES.txt" in tree:
        entries = tree[_EGG + "SOURCES.txt"].decode().splitlines()
        _require(all(item in tree for item in entries), "Unexpected source inventory path")


def _installed(root: Path, expected: dict[str, bytes]) -> None:
    for name, content in expected.items():
        _require(_read(root / name) == content, "Installed source or notice mismatch")
    for path in (root / _PACKAGE).rglob("*"):
        _direct(path)
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        if path.parent.name == "__pycache__" and path.suffix == ".pyc":
            source = path.parent.parent / (path.name.split(".")[0] + ".py")
            if source.relative_to(root).as_posix() in expected:
                continue
        _require(name in expected, "Unreviewed installed package file")


def _stable_archive(prefix: str, tree: dict[str, bytes]) -> bytes:
    """Rebuild only reviewed regular files, with fixed metadata and ordering."""
    data = io.BytesIO()
    with (
        gzip.GzipFile(filename="", fileobj=data, mode="wb", compresslevel=9, mtime=0) as gz,
        tarfile.open(mode="w|", fileobj=gz, format=tarfile.PAX_FORMAT) as archive,
    ):
        for key, content in sorted(tree.items()):
            item = tarfile.TarInfo(prefix + key)
            item.mode = 0o644
            item.mtime = 0
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    return data.getvalue()


def audit(
    wheel: Path,
    sdist: Path,
    *,
    source: Path,
    installed: Path | None = None,
    normalize: bool = False,
) -> dict:
    """Compare artifacts with a trusted clean source root and optional site-packages root."""
    reference = _inventory(source)
    project = tomllib.loads(reference["pyproject.toml"].decode())["project"]
    version = project["version"]
    _require(
        project["name"] == "quant-solution" and re.fullmatch(r"\d+\.\d+\.\d+", version) is not None,
        "Unexpected source identity",
    )
    stem = f"{_PACKAGE}-{version}"
    info = stem + ".dist-info/"
    _require(
        wheel.name == stem + "-py3-none-any.whl" and sdist.name == stem + ".tar.gz",
        "Unexpected distribution filename",
    )
    wheel_blob = _read(wheel, _MAX_TOTAL)
    sdist_blob = _read(sdist, _MAX_TOTAL)
    expected = {k[4:]: v for k, v in reference.items() if k.startswith("src/")}
    expected[info + "licenses/LICENSE"] = reference["LICENSE"]
    expected[info + "licenses/THIRD_PARTY.yml"] = reference["THIRD_PARTY.yml"]
    packaged = _wheel(wheel_blob, info, expected)
    tree = _sdist(sdist_blob, stem + "/", reference)
    _metadata(packaged[info + "METADATA"], version)
    _metadata(tree["PKG-INFO"], version)
    _generated(packaged, info, tree, project)
    if installed is not None:
        _installed(installed, expected)
    additional = {}
    if normalize:
        normalized = _stable_archive(stem + "/", tree)
        _require(_sdist(normalized, stem + "/", reference) == tree, "Changed sdist payload")
        dest = sdist.absolute().parent / "normalized" / sdist.name
        _direct(dest)
        dest.parent.mkdir(exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(normalized)
        _require(_read(dest, _MAX_TOTAL) == normalized, "Normalized archive write failed")
        additional["normalized_sha256"] = hashlib.sha256(normalized).hexdigest()
    return {
        **additional,
        "version": version,
        "sources": len(expected) - 2,
        "wheel_files": len(packaged),
        "sdist_files": len(tree),
        "installed_checked": installed is not None,
        "wheel_sha256": hashlib.sha256(wheel_blob).hexdigest(),
        "sdist_sha256": hashlib.sha256(sdist_blob).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("sdist", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--installed", type=Path, help="Optional site-packages root")
    parser.add_argument(
        "--normalize",
        action="store_true",
        help="Also create a reproducible copy under normalized/ next to the input sdist",
    )
    args = parser.parse_args(argv)
    try:
        result = audit(**vars(args))
    except Refused as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except Exception:  # noqa: BLE001 - malformed archives can contain sensitive error data
        print(json.dumps({"error": "Unreadable input or invalid distribution"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
