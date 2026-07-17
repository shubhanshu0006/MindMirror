"""Minimal offline-friendly PEP 517 backend for codexrec."""

from __future__ import annotations

import base64
import csv
import hashlib
import os
from pathlib import Path
from typing import Iterable
import zipfile

NAME = "codexrec"
VERSION = "0.1.0"
SUMMARY = "Linux-first PTY recorder for named interactive terminal sessions"
REQUIRES_PYTHON = ">=3.11"
ROOT = Path(__file__).resolve().parent
SRC_ROOT = ROOT / "src"
PACKAGE_ROOT = SRC_ROOT / NAME


def _dist_info_dir() -> str:
    return f"{NAME}-{VERSION}.dist-info"


def _wheel_name() -> str:
    return f"{NAME}-{VERSION}-py3-none-any.whl"


def _metadata_text() -> str:
    return "\n".join(
        [
            "Metadata-Version: 2.1",
            f"Name: {NAME}",
            f"Version: {VERSION}",
            f"Summary: {SUMMARY}",
            f"Requires-Python: {REQUIRES_PYTHON}",
            "",
        ]
    )


def _wheel_text() -> str:
    return "\n".join(
        [
            "Wheel-Version: 1.0",
            "Generator: codexrec.build_backend",
            "Root-Is-Purelib: true",
            "Tag: py3-none-any",
            "",
        ]
    )


def _entry_points_text() -> str:
    return "\n".join(
        [
            "[console_scripts]",
            "codexrec = codexrec.cli:main",
            "",
        ]
    )


def _hash_bytes(data: bytes) -> tuple[str, str]:
    digest = hashlib.sha256(data).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"sha256={encoded}", str(len(data))


def _write_dist_info(base: Path) -> Path:
    dist_info = base / _dist_info_dir()
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(_metadata_text(), encoding="utf-8")
    (dist_info / "WHEEL").write_text(_wheel_text(), encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(_entry_points_text(), encoding="utf-8")
    return dist_info


def _iter_package_files() -> Iterable[tuple[Path, str]]:
    for path in sorted(PACKAGE_ROOT.rglob("*")):
        if path.is_file():
            yield path, path.relative_to(SRC_ROOT).as_posix()


def _build_archive(
    wheel_directory: str,
    *,
    editable: bool,
    metadata_directory: str | None = None,
) -> str:
    target_dir = Path(wheel_directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = target_dir / _wheel_name()
    records: list[tuple[str, str, str]] = []

    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if editable:
            pth_name = f"{NAME}.pth"
            pth_bytes = f"{SRC_ROOT}\n".encode("utf-8")
            archive.writestr(pth_name, pth_bytes)
            records.append((pth_name, *_hash_bytes(pth_bytes)))
        else:
            for source_path, archive_name in _iter_package_files():
                data = source_path.read_bytes()
                archive.writestr(archive_name, data)
                records.append((archive_name, *_hash_bytes(data)))

        if metadata_directory:
            dist_info_src = Path(metadata_directory)
        else:
            temp_root = target_dir / ".codexrec-build-meta"
            dist_info_src = _write_dist_info(temp_root)
        for path in sorted(dist_info_src.rglob("*")):
            if not path.is_file():
                continue
            archive_name = f"{_dist_info_dir()}/{path.relative_to(dist_info_src).as_posix()}"
            data = path.read_bytes()
            archive.writestr(archive_name, data)
            records.append((archive_name, *_hash_bytes(data)))

        record_path = f"{_dist_info_dir()}/RECORD"
        rows = records + [(record_path, "", "")]
        record_text = ""
        for row in rows:
            record_text += ",".join(row) + "\n"
        archive.writestr(record_path, record_text.encode("utf-8"))

    return wheel_path.name


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, str] | None = None,
    metadata_directory: str | None = None,
) -> str:
    return _build_archive(wheel_directory, editable=False, metadata_directory=metadata_directory)


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, str] | None = None,
    metadata_directory: str | None = None,
) -> str:
    return _build_archive(wheel_directory, editable=True, metadata_directory=metadata_directory)


def prepare_metadata_for_build_wheel(
    metadata_directory: str,
    config_settings: dict[str, str] | None = None,
) -> str:
    return _write_dist_info(Path(metadata_directory)).name


def prepare_metadata_for_build_editable(
    metadata_directory: str,
    config_settings: dict[str, str] | None = None,
) -> str:
    return prepare_metadata_for_build_wheel(metadata_directory, config_settings)


def get_requires_for_build_wheel(config_settings: dict[str, str] | None = None) -> list[str]:
    return []


def get_requires_for_build_editable(config_settings: dict[str, str] | None = None) -> list[str]:
    return []
