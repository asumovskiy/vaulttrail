"""Portable paths and no-clobber publication on local filesystems."""

import ctypes
import os
import stat
import sys
import unicodedata
from pathlib import Path

from .errors import UnsafePath, VaultError

_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + number for prefix in ("LPT", "COM") for number in "0123456789¹²³"
}


def portable(path: str) -> str:
    if not path or len(path) > 4096:
        raise UnsafePath("Empty or oversized archive path")
    parts = path.split("/")
    if len(parts) > 128:
        raise UnsafePath("Directory nesting exceeds 128 components")
    for component in parts:
        if (
            not component
            or component.endswith((" ", "."))
            or component.partition(".")[0].rstrip(" ").upper() in _RESERVED
            or any(ord(c) < 32 or c in '<>:"\\|?*' or 0xD800 <= ord(c) <= 0xDFFF for c in component)
            or len(component.encode("utf-8")) > 255
        ):
            raise UnsafePath(f"Unsupported path component: {component!r}")
    return path


def folded(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def regular(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if is_link(info) or not expected(info.st_mode):
        raise UnsafePath(f"Links and special files are not supported: {path}")
    return info


def new_path(path: Path) -> Path:
    if not path.name or path.name in (".", ".."):
        raise UnsafePath("Choose a new name for the destination")
    portable(path.name)
    parent = path.parent.resolve(strict=True)
    regular(parent, directory=True)
    target = parent / path.name
    if os.path.lexists(target):
        raise UnsafePath(f"Destination already exists: {target}")
    return target


def publish(stage: Path, destination: Path) -> None:
    """An existing empty directory is also a collision. POSIX rename alone can replace it."""
    if os.name == "nt":
        os.rename(stage, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    encoded = (os.fsencode(stage), os.fsencode(destination))
    platform = str(sys.platform)
    if platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD (-100) and RENAME_NOREPLACE (1) from linux/fs.h.
        result = libc.renameat2(-100, encoded[0], -100, encoded[1], 1)
    elif platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(*encoded, 4)  # RENAME_EXCL
    else:
        raise VaultError("Atomic no-overwrite rename is unavailable on this system")
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def sync_directory(directory: Path) -> None:
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
