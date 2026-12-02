"""Persistent application settings for OC-Studio."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Dict


GITHUB_MIRROR_PRESETS: Dict[str, str] = {
    "direct": "",
    "ghfast": "https://ghfast.top/",
    "ghproxy_net": "https://ghproxy.net/",
    "ghproxy_cc": "https://mirror.ghproxy.com/",
}
_path_lock = threading.RLock()


def get_app_root() -> Path:
    """Return the root directory of OC-Studio (works in source and PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    with _path_lock:
        return _get_data_dir(bool(getattr(sys, "frozen", False)), sys.platform, str(get_app_root()))


@cache
def _get_data_dir(frozen: bool, platform: str, root: str) -> Path:
    app_root = Path(root)
    if not frozen:
        return app_root
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OC-Studio"
    try:
        with tempfile.NamedTemporaryFile(prefix=".ocs-write-", dir=app_root):
            pass
        return app_root
    except OSError:
        if platform == "win32":
            local_app_data = os.environ.get("LOCALAPPDATA")
            base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        else:
            base = Path.home() / ".local" / "share"
        return base / "OC-Studio"


def get_tools_dir() -> Path:
    return get_data_dir() / "tools"


def get_logs_dir() -> Path:
    return get_data_dir() / "logs"


def get_asset_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled = Path(meipass) / "assets" / name
            if bundled.exists():
                return bundled
    return get_app_root() / "assets" / name


def get_core_override_dir() -> Path:
    return get_data_dir() / "core_override"


def get_core_versions_dir() -> Path:
    return get_data_dir() / "core_versions"


def get_core_active_file() -> Path:
    return get_data_dir() / "core_active.json"


def get_default_output_dir() -> Path:
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        return Path.home() / "Documents" / "OC-Studio" / "Results"
    return get_data_dir() / "Results"


def _get_bundled_core_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled = Path(meipass) / "core"
            if bundled.exists():
                return bundled
    return get_app_root() / "core"


def _resolve_core_target() -> tuple[Path, str, bool]:
    active_file = get_core_active_file()
    try:
        active = json.loads(active_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        override = get_core_override_dir()
        if (override / "Scripts" / "utils.py").is_file():
            return override, "override", False
        return _get_bundled_core_dir(), "bundled", True
    except (OSError, ValueError):
        return _get_bundled_core_dir(), "bundled", False

    if isinstance(active, dict):
        if active.get("mode") == "bundled":
            return _get_bundled_core_dir(), "bundled", True
        selected = active.get("path")
        if isinstance(selected, str) and selected:
            path = active_file.parent / selected
            try:
                if (path / "Scripts" / "utils.py").is_file():
                    return path.resolve(), "override", True
            except (OSError, ValueError, RuntimeError):
                pass
    return _get_bundled_core_dir(), "bundled", False


def get_core_target() -> tuple[Path, str]:
    """Return the most recently selected core without changing the running core."""
    with _path_lock:
        path, source, _ = _resolve_core_target()
        return path, source


def _clean_inactive_cores(active: Path) -> None:
    try:
        data_dir = get_data_dir().resolve()
        versions = data_dir / get_core_versions_dir().name
        legacy = data_dir / get_core_override_dir().name
        active = active.resolve()
        candidates = [legacy]
        if not versions.is_symlink() and versions.resolve() == versions and versions.is_dir():
            candidates.extend(versions.iterdir())
    except (OSError, RuntimeError):
        return

    for candidate in candidates:
        try:
            if (
                not candidate.is_symlink()
                and candidate.resolve() == candidate
                and candidate.is_dir()
                and not active.is_relative_to(candidate)
                and not candidate.is_relative_to(active)
            ):
                shutil.rmtree(candidate)
        except (OSError, RuntimeError):
            continue


@cache
def _get_core_dir() -> Path:
    path, _, can_clean = _resolve_core_target()
    if can_clean:
        _clean_inactive_cores(path)
    return path


def get_core_dir() -> Path:
    """Pin the core directory for the life of the process."""
    with _path_lock:
        return _get_core_dir()


def clear_path_cache() -> None:
    with _path_lock:
        _get_data_dir.cache_clear()
        _get_core_dir.cache_clear()


def get_settings_path() -> Path:
    return get_data_dir() / "oc_studio_settings.json"


@dataclass
class AppSettings:
    language: str = "zh_CN"
    theme: str = "auto"  # auto | light | dark
    mirror_mode: str = "direct"  # direct | ghfast | ghproxy_net | ghproxy_cc | custom
    custom_mirror_url: str = ""
    http_proxy: str = ""
    output_dir: str = ""
    auto_check_core: bool = True

    def get_active_mirror_prefix(self) -> str:
        if self.mirror_mode == "custom":
            url = self.custom_mirror_url.strip()
            if url and not url.endswith("/"):
                url += "/"
            return url
        return GITHUB_MIRROR_PRESETS.get(self.mirror_mode, "")

    def get_effective_output_dir(self) -> Path:
        if self.output_dir.strip():
            return Path(self.output_dir.strip())
        return get_default_output_dir()

    @classmethod
    def load(cls) -> "AppSettings":
        path = get_settings_path()
        if not path.exists():
            path = get_app_root() / "oc_studio_settings.json"
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            valid_fields = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
            return cls(**valid_fields)
        except Exception:
            return cls()

    def save(self) -> bool:
        path = get_settings_path()
        temporary_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=f".{path.name}.", dir=path.parent, delete=False
            ) as fh:
                temporary_path = Path(fh.name)
                json.dump(asdict(self), fh, ensure_ascii=False, indent=2)
            os.replace(temporary_path, path)
        except OSError:
            return False
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return True
