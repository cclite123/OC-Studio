"""Inspect and sync the upstream OpCore-Simplify core submodule."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional

from app import APP_VERSION, UPSTREAM_REPO
from app.config import (
    AppSettings,
    GITHUB_MIRROR_PRESETS,
    _path_lock,
    get_core_active_file,
    get_core_target,
    get_core_versions_dir,
)


CORE_META_FILE = ".oc_studio_core_meta.json"
PROBE_TARGET_URL = "https://raw.githubusercontent.com/lzhoang2801/OpCore-Simplify/main/README.md"
_GIT_SHA = re.compile(r"[0-9a-fA-F]{40}")
_sync_lock = threading.Lock()


@dataclass
class CoreVersionInfo:
    local_sha: str
    local_date: str
    local_subject: str
    is_git_repo: bool
    remote_sha: Optional[str] = None
    remote_date: Optional[str] = None
    has_update: Optional[bool] = None
    error: Optional[str] = None
    source: str = "git"
    can_sync: bool = True
    remote_subject: Optional[str] = None

    @property
    def short_local_sha(self) -> str:
        return self.local_sha[:7] if self.local_sha else "未知"

    @property
    def short_remote_sha(self) -> str:
        return self.remote_sha[:7] if self.remote_sha else "未知"


def _run_git(args: list[str], cwd: Path, timeout: int = 20) -> tuple[int, str, str]:
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", "Git is not installed."
    except subprocess.TimeoutExpired:
        return 124, "", "The Git command timed out."
    except Exception as exc:
        return 1, "", str(exc)


def _read_core_meta(core_dir: Path, source: str) -> Optional[CoreVersionInfo]:
    try:
        raw = json.loads((core_dir / CORE_META_FILE).read_text(encoding="utf-8"))
        sha, date, subject = (raw.get(field) for field in ("sha", "date", "subject"))
        if all(isinstance(value, str) for value in (sha, date, subject)):
            return CoreVersionInfo(sha, date, subject, False, source=source)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def get_local_core_info() -> CoreVersionInfo:
    core_dir, source = get_core_target()
    if not core_dir.is_dir():
        return CoreVersionInfo("", "", "", False, error="未找到 core 内核目录", source=source)
    if source == "override":
        info = _read_core_meta(core_dir, source)
        if info:
            return info
    if not getattr(sys, "frozen", False) and (core_dir / ".git").exists():
        code, out, _ = _run_git(["log", "-1", "--format=%H|%ci|%s"], core_dir)
        parts = out.split("|", 2)
        if code == 0 and len(parts) == 3 and _GIT_SHA.fullmatch(parts[0]):
            return CoreVersionInfo(parts[0], parts[1].strip()[:19], parts[2].strip(), True)

    if source == "override":
        return CoreVersionInfo("", "", "", False, source=source)
    info = _read_core_meta(core_dir, source)
    if info:
        return info
    return CoreVersionInfo(
        local_sha="bundled",
        local_date="内置快照",
        local_subject="打包版内置内核",
        is_git_repo=False,
        source="bundled",
    )


def _get_ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _build_opener(settings: AppSettings) -> urllib.request.OpenerDirector:
    handlers = [urllib.request.HTTPSHandler(context=_get_ssl_context())]
    proxy = settings.http_proxy.strip()
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def probe_github_mirrors(settings: AppSettings, timeout: float = 5.0) -> List[Dict[str, Any]]:
    candidates = GITHUB_MIRROR_PRESETS.copy()
    custom = settings.custom_mirror_url.strip()
    if custom:
        candidates["custom"] = custom.rstrip("/") + "/"

    def probe(candidate: tuple[str, str]) -> Dict[str, Any]:
        key, prefix = candidate
        result = {"key": key, "prefix": prefix, "ok": False, "latency_ms": None, "error": ""}
        try:
            request = urllib.request.Request(
                prefix + PROBE_TARGET_URL,
                headers={"User-Agent": f"OC-Studio/{APP_VERSION}", "Range": "bytes=0-255"},
            )
            opener = _build_opener(settings)
            started = time.perf_counter()
            with opener.open(request, timeout=timeout) as response:
                status = response.getcode()
                if status in (200, 206):
                    sample = response.read(256).removeprefix(b"\xef\xbb\xbf").lstrip().lower()
                    headers = getattr(response, "headers", {})
                    content_type = headers.get("Content-Type", "").partition(";")[0].strip().lower()
                result["latency_ms"] = int((time.perf_counter() - started) * 1000)

            if status not in (200, 206):
                result["error"] = f"HTTP {status}"
            elif not sample:
                result["error"] = "Empty response"
            elif content_type in ("text/html", "application/xhtml+xml", "application/json") or sample.startswith(
                (b"<!doctype html", b"<html", b"<head", b"<body", b"<title", b"404:", b"403:", b"502:", b"503:")
            ):
                result["error"] = "Unexpected response"
            else:
                result["ok"] = True
        except Exception as exc:
            result["error"] = str(exc) or type(exc).__name__
        return result

    with ThreadPoolExecutor(max_workers=len(candidates)) as executor:
        results = list(executor.map(probe, candidates.items()))
    return sorted(
        results,
        key=lambda item: (not item["ok"], item["latency_ms"] if item["latency_ms"] is not None else 10**9),
    )


def check_upstream_core_update(settings: AppSettings) -> CoreVersionInfo:
    info = get_local_core_info()
    english = settings.language == "en_US"
    api_url = f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/main"
    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": f"OC-Studio/{APP_VERSION}", "Accept": "application/vnd.github+json"},
    )
    try:
        with _build_opener(settings).open(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        remote_sha = str(data.get("sha", "")).lower()
        if _GIT_SHA.fullmatch(remote_sha):
            commit = data.get("commit", {})
            date = commit.get("committer", {}).get("date", "")
            info.remote_date = date.replace("T", " ").removesuffix("Z")
            info.remote_subject = str(commit.get("message", "")).partition("\n")[0].strip()
            info.remote_sha = remote_sha
            if _GIT_SHA.fullmatch(info.local_sha):
                info.has_update = info.local_sha.lower() != remote_sha
            return info
        info.error = "Could not read the upstream commit." if english else "无法解析上游提交记录。"
    except Exception as exc:
        info.error = f"Could not check for upstream updates: {exc}" if english else f"检查上游更新失败：{exc}"
    return info


def _extract_core_archive(archive_path: Path, destination: Path, *, english: bool = False) -> Path:
    root = destination.resolve()
    unsafe_path = "The core archive contains an unsafe path: " if english else "内核压缩包包含不安全的路径："
    with zipfile.ZipFile(archive_path) as archive:
        members = []
        for member in archive.infolist():
            name = member.filename.replace("\\", "/")
            relative = PurePosixPath(name)
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or any(
                    ":" in part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                    for part in relative.parts
                )
                or stat.S_ISLNK(member.external_attr >> 16)
            ):
                raise ValueError(f"{unsafe_path}{member.filename}")
            target = root.joinpath(*relative.parts).resolve()
            if target == root or not target.is_relative_to(root):
                raise ValueError(f"{unsafe_path}{member.filename}")
            members.append((member, target))
        for member, target in members:
            if member.is_dir() or member.filename.endswith("\\"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)

    core_roots = [
        path.parent.parent for path in root.rglob("utils.py") if path.parent.name == "Scripts" and path.is_file()
    ]
    if len(core_roots) != 1:
        raise ValueError(
            "The core archive must contain exactly one directory with Scripts/utils.py."
            if english else "内核压缩包中应有且仅有一个包含 Scripts/utils.py 的根目录。"
        )
    return core_roots[0]


def _download_core(settings: AppSettings, work_dir: Path, remote_sha: str) -> Path:
    archive_url = f"https://github.com/{UPSTREAM_REPO}/archive/{remote_sha}.zip"
    mirror = settings.get_active_mirror_prefix()
    urls = [mirror + archive_url, archive_url] if mirror else [archive_url]
    opener = _build_opener(settings)
    for index, url in enumerate(urls):
        try:
            archive_path = work_dir / f"core-{index}.zip"
            req = urllib.request.Request(url, headers={"User-Agent": f"OC-Studio/{APP_VERSION}"})
            with opener.open(req, timeout=30) as response, archive_path.open("wb") as output:
                shutil.copyfileobj(response, output)
            destination = work_dir / f"extracted-{index}"
            destination.mkdir()
            return _extract_core_archive(archive_path, destination, english=settings.language == "en_US")
        except Exception:
            if index == len(urls) - 1:
                raise

    raise RuntimeError("未找到可用的内核下载地址")


def _write_core_selection(selection: dict[str, str]) -> None:
    path = get_core_active_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=f".{path.name}.", dir=path.parent, delete=False
        ) as file:
            temporary_path = Path(file.name)
            json.dump(selection, file, ensure_ascii=False)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _sync_git_core(settings: AppSettings, core_dir: Path) -> tuple[bool, str]:
    english = settings.language == "en_US"
    proxy = settings.http_proxy.strip()
    git_options = ["-c", f"http.proxy={proxy}", "-c", f"https.proxy={proxy}"] if proxy else []
    code, out, err = _run_git([*git_options, "fetch", "origin", "main"], core_dir, timeout=60)
    if code != 0:
        return False, f"Could not fetch upstream: {err or out}" if english else f"拉取上游失败：{err or out}"

    code, out, err = _run_git(["merge", "--ff-only", "FETCH_HEAD"], core_dir)
    if code != 0:
        status_code, changes, status_error = _run_git(
            ["status", "--porcelain", "--untracked-files=no"], core_dir
        )
        if status_code != 0:
            return False, f"Could not read Git status: {status_error}" if english else f"无法读取 Git 状态：{status_error}"
        if changes:
            return False, (
                "The core has local changes to tracked files. Save them before syncing."
                if english else "内核有已跟踪文件的本地修改，请先保存这些修改再同步。"
            )
        check_code, check_out, check_error = _run_git(
            ["read-tree", "--dry-run", "-m", "-u", "HEAD", "FETCH_HEAD"], core_dir
        )
        if check_code != 0:
            detail = check_error or check_out
            return False, (
                f"Could not safely switch the core to the upstream commit: {detail}"
                if english else f"无法安全切换至上游内核提交：{detail}"
            )
        code, out, err = _run_git(["reset", "--hard", "FETCH_HEAD"], core_dir)
        if code != 0:
            return False, f"Could not reset the core: {err or out}" if english else f"更新内核提交失败：{err or out}"

    new_info = get_local_core_info()
    message = (
        f"Core synced to commit {new_info.short_local_sha} ({new_info.local_date}). Restart the app to apply it."
        if english else f"内核已同步至提交 {new_info.short_local_sha}（{new_info.local_date}）。重启应用后生效。"
    )
    return True, f"{message}\n{out}".rstrip()


def sync_upstream_core(settings: Optional[AppSettings] = None) -> tuple[bool, str]:
    if settings is None:
        settings = AppSettings.load()
    english = settings.language == "en_US"
    with _sync_lock:
        info = get_local_core_info()
        if info.is_git_repo:
            core_dir, _ = get_core_target()
            return _sync_git_core(settings, core_dir)

        upstream = check_upstream_core_update(settings)
        remote_sha = upstream.remote_sha
        if not remote_sha or not _GIT_SHA.fullmatch(remote_sha):
            fallback = "Could not identify the upstream core commit." if english else "无法获取上游内核提交。"
            return False, upstream.error or fallback
        remote_sha = remote_sha.lower()
        try:
            versions = get_core_versions_dir()
            versions = versions.parent.resolve() / versions.name
            versions.mkdir(parents=True, exist_ok=True)
            if versions.is_symlink() or versions.resolve() != versions:
                detail = f"Invalid core versions directory: {versions}" if english else f"内核版本目录无效：{versions}"
                raise OSError(detail)
            with tempfile.TemporaryDirectory(prefix=".ocs-core-", dir=versions.parent) as temporary:
                staged_core = _download_core(settings, Path(temporary), remote_sha)
                metadata = {
                    "sha": remote_sha,
                    "date": upstream.remote_date or "",
                    "subject": upstream.remote_subject or "",
                }
                (staged_core / CORE_META_FILE).write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                version_dir = versions / f"{remote_sha[:12]}-{time.time_ns()}"
                with _path_lock:
                    os.replace(staged_core, version_dir)
                    _write_core_selection({"path": str(version_dir), "sha": remote_sha})
        except Exception as exc:
            return False, f"Could not sync the core: {exc}" if english else f"同步内核失败：{exc}"

        date = upstream.remote_date or ("unknown date" if english else "日期未知")
        if english:
            return True, f"Core synced to commit {remote_sha[:7]} ({date}). Restart the app to apply it."
        return True, f"内核已同步至最新提交 {remote_sha[:7]}（{date}）。重启应用后生效。"


def reset_core_override(lang: str = "zh_CN") -> tuple[bool, str]:
    english = lang == "en_US"
    with _sync_lock:
        try:
            with _path_lock:
                _write_core_selection({"mode": "bundled"})
        except OSError as exc:
            return False, f"Could not restore the bundled core: {exc}" if english else f"重置内核覆盖失败：{exc}"
    if english:
        return True, "The bundled core is selected. Restart the app to apply it."
    return True, "已恢复默认内核，重启应用后生效。"
