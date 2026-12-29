"""Build invented archives in memory. Never extract or import their contents."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import runpy
import stat
import tarfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

_TOOL = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "audit_dist.py"))
_STEM = "quant_solution-0.2.1"
_INFO = _STEM + ".dist-info/"
_NOTICE = _INFO + "licenses/THIRD_PARTY.yml"
_INIT = "quant_solution/__init__.py"
_RECORD = _INFO + "RECORD"
_METADATA = b"Name: quant-solution\nVersion: 0.2.1\nLicense-Expression: Apache-2.0\nLicense-File: LICENSE\nLicense-File: THIRD_PARTY.yml\n\n"
_DATA = {
    "README.md": b"Example",
    "LICENSE": b"Example license",
    "THIRD_PARTY.yml": b"example: true\n",
    "pyproject.toml": b'[project]\nname = "quant-solution"\nversion = "0.2.1"\n',
    "uv.lock": b"version = 1\n",
    "src/" + _INIT: b"# Synthetic module\n",
    "src/quant_solution/nested/example.py": b"# Another module\n",
    "docs/example.md": b"# An example",
    "tests/test_example.py": b"# Test",
}


def _write(folder: Path, name: str, data: bytes) -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _record(files: dict[str, bytes]) -> bytes:
    rows = []
    for name, data in files.items():
        value = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{name},sha256={value},{len(data)}\n")
    rows.append(f"{_RECORD},,\n")
    return "".join(rows).encode()


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.source = folder / "source"
        self.installed = folder / "site-packages"
        self.whl = folder / (_STEM + "-py3-none-any.whl")
        self.sdist = folder / (_STEM + ".tar.gz")
        self.files = {name[4:]: data for name, data in _DATA.items() if name.startswith("src/")}
        self.files[_INFO + "licenses/LICENSE"] = _DATA["LICENSE"]
        self.files[_NOTICE] = _DATA["THIRD_PARTY.yml"]
        for name, data in self.files.items():
            _write(self.installed, name, data)
        for name, data in _DATA.items():
            _write(self.source, name, data)
        self.files.update(
            {
                _INFO + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                _INFO + "METADATA": _METADATA,
                _INFO + "entry_points.txt": b"",
                _INFO + "top_level.txt": b"quant_solution\n",
            }
        )
        self.source_files = {**_DATA, "PKG-INFO": _METADATA}
        self.wheel()
        self.tar()

    def wheel(self, *, record=None, link=None):
        with zipfile.ZipFile(self.whl, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, data in self.files.items():
                info = zipfile.ZipInfo(name)
                info.external_attr = (stat.S_IFLNK if name == link else stat.S_IFREG) << 16
                z.writestr(info, data)
            z.writestr(_RECORD, _record(self.files) if record is None else record)

    def tar(self, extra=()):
        with tarfile.open(self.sdist, "w:gz") as bundle:
            for key, data in self.source_files.items():
                item = tarfile.TarInfo(_STEM + "/" + key)
                item.size = len(data)
                bundle.addfile(item, io.BytesIO(data))
            for member in extra:
                bundle.addfile(member)

    def audit(self):
        return _TOOL["audit"](self.whl, self.sdist, source=self.source, installed=self.installed)

    def test_reproducible_copy_uses_checked_bytes_and_never_overwrites(self):
        original = self.sdist.read_bytes()
        out = self.sdist.parent / "normalized" / self.sdist.name
        result = _TOOL["audit"](self.whl, self.sdist, source=self.source, normalize=True)
        self.assertEqual(self.sdist.read_bytes(), original)
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), result["normalized_sha256"])
        other = _TOOL["audit"](self.whl, out, source=self.source)
        self.assertEqual(other["sdist_sha256"], result["normalized_sha256"])
        reverse = dict(reversed(list(self.source_files.items())))
        self.assertEqual(_TOOL["_stable_archive"](_STEM + "/", reverse), out.read_bytes())
        with self.assertRaises(FileExistsError):
            _TOOL["audit"](self.whl, self.sdist, source=self.source, normalize=True)

    def test_normalization_never_rescues_a_failed_audit(self):
        self.source_files["unexpected.sqlite"] = b"unapproved"
        self.tar()
        with self.assertRaises(ValueError):
            _TOOL["audit"](self.whl, self.sdist, source=self.source, normalize=True)
        self.assertFalse((self.sdist.parent / "normalized").exists())

    def test_exact_reference_and_installed_sources(self):
        result = self.audit()
        self.assertEqual(result["sources"], 2)
        self.assertEqual(result["wheel_sha256"], hashlib.sha256(self.whl.read_bytes()).hexdigest())
        self.assertEqual(
            result["sdist_sha256"], hashlib.sha256(self.sdist.read_bytes()).hexdigest()
        )
        self.assertTrue(result["installed_checked"])
        self.assertNotIn(str(self.source), json.dumps(result))

    def test_reject_extra_files_and_paths_even_with_valid_record(self):
        for name in (
            "quant_solution/extra.py",
            "quant_solution/.env",
            "quant_solution/a.sqlite",
            "../x",
            "/x",
            "quant_solution\\extra.py",
            "quant_solution/../extra.py",
            "quant_solution/__INIT__.py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.files[name] = b""
                self.wheel()
                del self.files[name]
                self.audit()

    def test_reject_links_in_allowed_members(self):
        self.wheel(link=_INIT)
        with self.assertRaises(ValueError):
            self.audit()
        self.wheel()
        del self.source_files["src/" + _INIT]
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            item = tarfile.TarInfo(_STEM + "/src/" + _INIT)
            item.type = kind
            item.linkname = "target"
            self.tar([item])
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.audit()

    def test_reject_extra_sdist_members_and_duplicate_names(self):
        for name in (
            "../note",
            "README.md",
            "tests/unapproved.txt",
            ".local/cache",
            "docs/../docs/example.md",
        ):
            self.tar([tarfile.TarInfo(_STEM + "/" + name)])
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.audit()

    def test_reject_invalid_record_even_with_original_files(self):
        data = _record(self.files)
        first, rest = data.split(b"\n", 1)
        for invalid in (
            rest,
            first + b"\n" + data,
            data.replace(b"sha256=", b"sha384=", 1),
            data.replace(first, first + b"0", 1),
            data.rstrip() + b"1",
            data.replace(b"sha256=", b"sha256=A", 1),
        ):
            self.wheel(record=invalid)
            with self.assertRaises(ValueError):
                self.audit()

    def test_source_and_notice_completeness(self):
        for path in (_INIT, _NOTICE):
            original = self.files.pop(path)
            self.wheel()
            with self.assertRaises(ValueError):
                self.audit()
            self.files[path] = original + b"\n"
            self.wheel()
            with self.assertRaises(ValueError):
                self.audit()
            self.files[path] = original
        self.wheel()
        for path in ("README.md", "docs/example.md", "THIRD_PARTY.yml", "src/" + _INIT):
            original = self.source_files.pop(path)
            self.tar()
            with self.assertRaises(ValueError):
                self.audit()
            self.source_files[path] = original

    def test_modified_and_extra_installed_files(self):
        _write(self.installed, "quant_solution/extra.py", b"")
        with self.assertRaises(ValueError):
            self.audit()
        (self.installed / "quant_solution/extra.py").unlink()
        _write(self.installed, _INIT, b"")
        with self.assertRaises(ValueError):
            self.audit()

    def test_disclosure_check_is_independent_of_hashes_and_suppresses_details(self):
        for token in (
            b"ghp_" + b"a" * 30,
            b"api_key" + b'="example-credential"',
            b"Q" + b":/local/example",
            b"-----BEGIN " + b"PRIVATE KEY-----",
            b"Authorization: Bearer " + b"a" * 20,
        ):
            self.files[_INFO + "METADATA"] = _METADATA + token
            self.wheel()
            log = io.StringIO()
            with self.subTest(size=len(token)), redirect_stdout(log):
                code = _TOOL["main"]([str(self.whl), str(self.sdist), "--source", str(self.source)])
                self.assertEqual(code, 1)
                self.assertNotIn(token.decode(), log.getvalue())
                self.assertNotIn(str(self.source), log.getvalue())
                self.assertIn("error", json.loads(log.getvalue()))

    def test_generated_metadata_must_match_reviewed_configuration(self):
        self.source_files["setup.cfg"] = b"[egg_info]\ntag_build = \ntag_date = 0\n"
        self.tar()
        self.audit()
        self.files[_INFO + "entry_points.txt"] = b"[console_scripts]\nextra = example:main\n"
        self.wheel()
        with self.assertRaises(ValueError):
            self.audit()
        self.files[_INFO + "entry_points.txt"] = b""
        self.wheel()
        self.source_files["setup.cfg"] += b"[options]\nextra = true\n"
        self.tar()
        with self.assertRaises(ValueError):
            self.audit()

    def test_missing_or_unapproved_metadata(self):
        for data in (
            _METADATA.replace(b"Apache-2.0", b"MIT"),
            _METADATA.replace(b"THIRD_PARTY.yml", b"other.md"),
            _METADATA.replace(b"0.2.1", b"0.2.2"),
            b"License: example\n" + _METADATA,
        ):
            self.source_files["PKG-INFO"] = data
            self.tar()
            with self.assertRaises(ValueError):
                self.audit()
