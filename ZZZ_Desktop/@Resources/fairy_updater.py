"""Official GitHub Releases update checker and safe self-updater for ZZZ Desktop."""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import zipfile

SCRIPT_DIR = Path(__file__).resolve().parent
SUITE_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import fairy_backend

DEFAULT_VERSION_PATH = SCRIPT_DIR / "VERSION"
DEFAULT_GITHUB_REPO = "Heliopoliz/zzzdesktop"
DEFAULT_CHECK_INTERVAL_SECONDS = 1800
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0
DEFAULT_UPDATE_LOCK_PATH = Path(tempfile.gettempdir()) / "zzz_fairy_update.lock"

REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VERSION_PARSE_RE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+)*)(?:-(.+))?\s*$")
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "api.github.com",
        "github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
    }
)
PRESERVED_SUITE_RELPATHS = frozenset(
    {
        "@Resources/fairy_apps.json",
        "@Resources/fairy_output.txt",
    }
)
PRESERVED_SUITE_DIR_PREFIX = "@Resources/Fonts"


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    name: str
    body: str
    html_url: str
    zipball_url: str
    published_at: str


@dataclass(frozen=True)
class UpdateCheckResult:
    status: str
    current_version: str
    latest_version: str | None = None
    release: ReleaseInfo | None = None
    update_available: bool = False
    from_cache: bool = False
    error: str | None = None


@dataclass(frozen=True)
class UpdateApplyResult:
    ok: bool
    updated: bool
    previous_version: str
    new_version: str
    mode: str
    message: str
    needs_refresh: bool = False


def resolve_github_repo(explicit: str | None = None) -> str:
    """Resolve and validate owner/repo slug from arg, env var, or default."""
    raw = (explicit or "").strip() or os.environ.get("FAIRY_UPDATE_REPO", "").strip() or DEFAULT_GITHUB_REPO
    if not REPO_SLUG_RE.match(raw) or ".." in raw:
        raise ValueError(f"无效的 GitHub 仓库标识：{raw!r}")
    return raw


def is_auto_check_enabled() -> bool:
    """Return whether background automatic GitHub Release checks are enabled."""
    mode = os.environ.get("FAIRY_AUTO_UPDATE_CHECK", "on").strip().lower()
    return mode not in {"0", "false", "off", "no", "none", "disabled"}


def resolve_check_interval_seconds() -> int:
    """Resolve cache TTL for quiet update checks (minimum 5 minutes)."""
    raw = os.environ.get("FAIRY_UPDATE_INTERVAL_MINUTES", "").strip()
    if raw:
        try:
            minutes = int(raw)
            return max(5, minutes) * 60
        except ValueError:
            pass
    return DEFAULT_CHECK_INTERVAL_SECONDS


def resolve_update_state_path(explicit: Path | None = None) -> Path:
    """Resolve persistent update check cache JSON path."""
    if explicit is not None:
        return Path(explicit)
    override = os.environ.get("FAIRY_UPDATE_STATE_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "ZZZ_Desktop" / "update_state.json"
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "zzz_desktop" / "update_state.json"


def get_local_version(version_path: Path | None = None) -> str:
    """Read the installed suite version string, defaulting to 0.0.0 if missing."""
    path = Path(version_path) if version_path is not None else DEFAULT_VERSION_PATH
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"
    return raw or "0.0.0"


def normalize_version(raw: str) -> str:
    """Strip surrounding whitespace and any leading 'v'/'V' prefix."""
    text = (raw or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:].strip()
    return text


def format_version(raw: str) -> str:
    """Format a version string with a single leading lowercase 'v'."""
    norm = normalize_version(raw)
    return f"v{norm}" if norm else ""


def parse_version(raw: str) -> tuple[tuple[int, ...], int, str] | None:
    """Parse a version tag like v0.2.0 or v0.1-checkpoint-1 into a comparable tuple."""
    match = VERSION_PARSE_RE.match(raw or "")
    if not match:
        return None
    nums = tuple(int(part) for part in match.group(1).split("."))
    suffix = (match.group(2) or "").strip().lower()
    is_final = 0 if suffix else 1
    return nums, is_final, suffix


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if latest is strictly newer than current."""
    latest_parsed = parse_version(latest)
    current_parsed = parse_version(current)
    if latest_parsed is None or current_parsed is None:
        latest_norm = normalize_version(latest)
        current_norm = normalize_version(current)
        return bool(latest_norm) and latest_norm.lower() != current_norm.lower()

    l_nums, l_final, l_suffix = latest_parsed
    c_nums, c_final, c_suffix = current_parsed
    max_len = max(len(l_nums), len(c_nums))
    l_padded = l_nums + (0,) * (max_len - len(l_nums))
    c_padded = c_nums + (0,) * (max_len - len(c_nums))
    return (l_padded, l_final, l_suffix) > (c_padded, c_final, c_suffix)


def _release_to_dict(release: ReleaseInfo) -> dict[str, str]:
    return {
        "tag_name": release.tag_name,
        "name": release.name,
        "body": release.body,
        "html_url": release.html_url,
        "zipball_url": release.zipball_url,
        "published_at": release.published_at,
    }


def _release_from_dict(data: Any) -> ReleaseInfo | None:
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    return ReleaseInfo(
        tag_name=tag,
        name=str(data.get("name") or tag),
        body=str(data.get("body") or ""),
        html_url=str(data.get("html_url") or ""),
        zipball_url=str(data.get("zipball_url") or ""),
        published_at=str(data.get("published_at") or ""),
    )


def load_update_state(state_path: Path) -> dict[str, Any]:
    """Load cached update state JSON, returning an empty dict if missing or corrupt."""
    try:
        raw = Path(state_path).read_text(encoding="utf-8")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def save_update_state(state_path: Path, data: dict[str, Any]) -> None:
    """Persist update state JSON atomically."""
    try:
        fairy_backend.atomic_write_text(
            Path(state_path),
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        )
    except OSError:
        pass


def _validate_https_download_url(url: str) -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError(f"拒绝访问非受信任的下载链接：{url!r}")
    return url.strip()


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _validate_https_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _github_headers(current_version: str, *, etag: str | None = None, accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": f"ZZZ-Desktop-Fairy-Updater/{normalize_version(current_version) or '0.0.0'}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if etag:
        headers["If-None-Match"] = etag
    token = os.environ.get("FAIRY_GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_latest_release(
    repo: str,
    *,
    current_version: str,
    etag: str | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
    opener: Any | None = None,
) -> tuple[str, ReleaseInfo | None, str | None]:
    """Query GitHub's latest published non-draft, non-prerelease Release endpoint."""
    url = _validate_https_download_url(f"https://api.github.com/repos/{repo}/releases/latest")
    req = urllib.request.Request(url, headers=_github_headers(current_version, etag=etag))
    http_opener = opener if opener is not None else urllib.request.build_opener(_SafeRedirectHandler())

    try:
        with http_opener.open(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
            resp_headers = getattr(resp, "headers", None)
            new_etag = resp_headers.get("ETag") if resp_headers is not None else None
            if status_code == 304:
                return ("not_modified", None, etag)
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return ("not_modified", None, etag)
        if exc.code == 404:
            return ("no_release", None, None)
        if exc.code in (403, 429):
            raise RuntimeError(f"GitHub API 请求受限 (HTTP {exc.code})，可稍后再试或设置 FAIRY_GITHUB_TOKEN。") from exc
        raise RuntimeError(f"GitHub Releases 查询失败 (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise RuntimeError(f"无法连接 GitHub Releases：{exc}") from exc

    if not isinstance(payload, dict):
        return ("no_release", None, new_etag)
    if payload.get("draft") or payload.get("prerelease"):
        return ("no_release", None, new_etag)
    release = _release_from_dict(payload)
    if release is None:
        return ("no_release", None, new_etag)
    return ("ok", release, new_etag)


def _result_from_release(
    current_version: str,
    release: ReleaseInfo | None,
    *,
    from_cache: bool,
) -> UpdateCheckResult:
    if release is None:
        return UpdateCheckResult(
            status="no_release",
            current_version=current_version,
            latest_version=None,
            release=None,
            update_available=False,
            from_cache=from_cache,
        )
    newer = is_newer_version(release.tag_name, current_version)
    return UpdateCheckResult(
        status="update_available" if newer else "up_to_date",
        current_version=current_version,
        latest_version=release.tag_name,
        release=release,
        update_available=newer,
        from_cache=from_cache,
    )


def check_for_update(
    *,
    repo: str | None = None,
    current_version: str | None = None,
    version_path: Path | None = None,
    state_path: Path | None = None,
    force: bool = False,
    interval_seconds: int | None = None,
    now_fn: Callable[[], float] = time.time,
    release_fetcher: Callable[..., Any] | None = None,
) -> UpdateCheckResult:
    """Check GitHub Releases for a newer official version with ETag + TTL caching."""
    resolved_current = (
        current_version.strip()
        if current_version is not None and current_version.strip()
        else get_local_version(version_path)
    )
    try:
        resolved_repo = resolve_github_repo(repo)
    except ValueError as exc:
        return UpdateCheckResult(status="error", current_version=resolved_current, error=str(exc))

    resolved_state_path = resolve_update_state_path(state_path)
    state = load_update_state(resolved_state_path)
    same_repo = state.get("repo") == resolved_repo
    cached_release = _release_from_dict(state.get("latest_release")) if same_repo else None
    cached_etag = state.get("etag") if same_repo and isinstance(state.get("etag"), str) else None
    last_checked = state.get("last_checked_at")
    interval = resolve_check_interval_seconds() if interval_seconds is None else max(0, interval_seconds)
    now = now_fn()

    if (
        not force
        and same_repo
        and isinstance(last_checked, (int, float))
        and (now - float(last_checked)) < interval
    ):
        return _result_from_release(resolved_current, cached_release, from_cache=True)

    fetcher = fetch_latest_release if release_fetcher is None else release_fetcher
    try:
        fetch_status, release, new_etag = fetcher(
            resolved_repo,
            current_version=resolved_current,
            etag=cached_etag,
        )
    except Exception as exc:
        return UpdateCheckResult(
            status="error",
            current_version=resolved_current,
            latest_version=cached_release.tag_name if cached_release else None,
            release=cached_release,
            update_available=False,
            from_cache=False,
            error=str(exc),
        )

    if fetch_status == "not_modified":
        active_release = cached_release
        active_etag = cached_etag
    elif fetch_status == "no_release":
        active_release = None
        active_etag = new_etag
    else:
        active_release = release
        active_etag = new_etag

    updated_state = dict(state)
    updated_state["repo"] = resolved_repo
    updated_state["last_checked_at"] = now
    updated_state["etag"] = active_etag
    updated_state["latest_release"] = _release_to_dict(active_release) if active_release else None
    save_update_state(resolved_state_path, updated_state)

    return _result_from_release(resolved_current, active_release, from_cache=False)


def format_check_reply(result: UpdateCheckResult) -> str:
    """Format a concise single-line [UPDATE]/[WARN] status string for Fairy replies."""
    current_label = format_version(result.current_version) or "v0.0.0"
    if result.status == "update_available" and result.latest_version:
        return (
            f"[UPDATE] 发现官方新版本 {format_version(result.latest_version)}"
            f"（当前 {current_label}），可对我说「更新」升级。"
        )
    if result.status == "up_to_date":
        return f"[UPDATE] 当前已是最新官方版本 {current_label}。"
    if result.status == "no_release":
        return f"[UPDATE] 仓库暂未发布官方 Release（当前 {current_label}）。"
    if result.status == "disabled":
        return f"[UPDATE] 自动检查更新已关闭（当前 {current_label}）。"
    return f"[WARN] 检查更新失败：{result.error or '未知错误'}"


def run_background_check(
    *,
    repo: str | None = None,
    current_version: str | None = None,
    version_path: Path | None = None,
    state_path: Path | None = None,
    output_path: Path | None = None,
    rainmeter_exe: str | None = None,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    force: bool = False,
    quiet: bool = True,
    check_fn: Callable[..., UpdateCheckResult] | None = None,
    verbose: bool = False,
) -> UpdateCheckResult:
    """Check GitHub Releases and push badge + one-time terminal notifications."""
    resolved_current = (
        current_version.strip()
        if current_version is not None and current_version.strip()
        else get_local_version(version_path)
    )
    resolved_state_path = resolve_update_state_path(state_path)
    target_output = Path(output_path) if output_path is not None else fairy_backend.DEFAULT_OUTPUT_PATH

    if quiet and not is_auto_check_enabled():
        if notify_rainmeter:
            fairy_backend.notify_rainmeter_update_state(
                rainmeter_exe,
                terminal_config,
                available=False,
                latest_version="",
            )
        return UpdateCheckResult(status="disabled", current_version=resolved_current)

    checker = check_for_update if check_fn is None else check_fn
    result = checker(
        repo=repo,
        current_version=current_version,
        version_path=version_path,
        state_path=resolved_state_path,
        force=force,
    )
    fairy_backend._log_verbose(
        verbose,
        f"update_check status={result.status} current={result.current_version} "
        f"latest={result.latest_version} cache={result.from_cache} error={result.error}",
    )

    if result.update_available and result.latest_version:
        latest_label = format_version(result.latest_version)
        current_label = format_version(result.current_version)
        if notify_rainmeter:
            fairy_backend.notify_rainmeter_update_state(
                rainmeter_exe,
                terminal_config,
                available=True,
                latest_version=latest_label,
            )
        state = load_update_state(resolved_state_path)
        notified = str(state.get("notified_version") or "")
        should_notify_text = (not quiet) or (
            normalize_version(notified).lower() != normalize_version(result.latest_version).lower()
        )
        if should_notify_text:
            notice = (
                f"[UPDATE] 检测到官方新版本 {latest_label}（当前 {current_label}）。"
                "直接对我说「更新」或点击右上角徽标即可升级。"
            )
            try:
                fairy_backend.atomic_write_text(target_output, notice)
            except OSError:
                pass
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_terminal(rainmeter_exe, terminal_config)
            state["notified_version"] = result.latest_version
            save_update_state(resolved_state_path, state)
    elif result.status in ("up_to_date", "no_release"):
        if notify_rainmeter:
            fairy_backend.notify_rainmeter_update_state(
                rainmeter_exe,
                terminal_config,
                available=False,
                latest_version="",
            )
        if not quiet:
            try:
                fairy_backend.atomic_write_text(target_output, format_check_reply(result))
            except OSError:
                pass
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_terminal(rainmeter_exe, terminal_config)
    else:
        if not quiet:
            try:
                fairy_backend.atomic_write_text(target_output, format_check_reply(result))
            except OSError:
                pass
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_terminal(rainmeter_exe, terminal_config)
        elif notify_rainmeter and result.release is not None and is_newer_version(
            result.release.tag_name, result.current_version
        ):
            fairy_backend.notify_rainmeter_update_state(
                rainmeter_exe,
                terminal_config,
                available=True,
                latest_version=format_version(result.release.tag_name),
            )

    return result


def detect_install_mode(suite_dir: Path = SUITE_DIR) -> tuple[str, Path]:
    """Detect whether ZZZ_Desktop is running from a Git repo or standalone ZIP copy."""
    resolved_suite = Path(suite_dir).resolve()
    repo_root = resolved_suite.parent
    if (repo_root / ".git").exists() and shutil.which("git"):
        return ("git", repo_root)
    return ("zip", resolved_suite)


def _resolve_pip_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return sys.executable


def _install_requirements(
    requirements_path: Path,
    *,
    runner: Callable[..., Any] = subprocess.run,
    timeout: float = 180.0,
) -> tuple[bool, str]:
    argv = [
        _resolve_pip_python(),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "-q",
        "-r",
        str(requirements_path),
    ]
    kwargs: dict[str, Any] = {
        "shell": False,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
    }
    if sys.platform == "win32" and runner is subprocess.run:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = runner(argv, **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, str(exc))
    if getattr(proc, "returncode", 1) != 0:
        detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        return (False, detail[:240] or f"pip exit {proc.returncode}")
    return (True, "")


def _run_git(
    repo_root: Path,
    args: list[str],
    *,
    runner: Callable[..., Any] = subprocess.run,
    timeout: float = 30.0,
) -> Any:
    kwargs: dict[str, Any] = {
        "cwd": str(repo_root),
        "shell": False,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
    }
    if sys.platform == "win32" and runner is subprocess.run:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return runner(["git", *args], **kwargs)


def _apply_git_update(
    repo_root: Path,
    target_tag: str,
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[bool, str, Path | None]:
    try:
        status_proc = _run_git(repo_root, ["status", "--porcelain", "--untracked-files=no"], runner=runner)
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, f"[WARN] 无法检查 Git 状态：{exc}", None)
    if status_proc.returncode != 0:
        err = (status_proc.stderr or status_proc.stdout or "").strip()
        return (False, f"[WARN] Git 状态检查失败：{err or status_proc.returncode}", None)

    dirty_lines = [line.strip() for line in (status_proc.stdout or "").splitlines() if line.strip()]
    if dirty_lines:
        names = ", ".join(line[2:].strip() if len(line) > 2 else line for line in dirty_lines[:3])
        if len(dirty_lines) > 3:
            names += " ..."
        return (
            False,
            f"[WARN] 检测到本地代码存在未提交修改（{names}），为保护您的数据已取消自动更新。请先提交或暂存修改后再更新。",
            None,
        )

    try:
        fetch_proc = _run_git(repo_root, ["fetch", "origin", "--tags", "--force"], runner=runner, timeout=60.0)
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, f"[WARN] 拉取 GitHub 更新失败：{exc}", None)
    if fetch_proc.returncode != 0:
        err = (fetch_proc.stderr or fetch_proc.stdout or "").strip()
        return (False, f"[WARN] 拉取 GitHub 更新失败：{err or fetch_proc.returncode}", None)

    tag_ref = f"refs/tags/{target_tag}"
    verify_proc = _run_git(repo_root, ["rev-parse", "--verify", tag_ref], runner=runner)
    if verify_proc.returncode != 0:
        return (False, f"[WARN] 未找到官方发布标签 {target_tag}，请稍后重试。", None)

    branch_proc = _run_git(repo_root, ["symbolic-ref", "--short", "HEAD"], runner=runner)
    on_branch = branch_proc.returncode == 0 and bool((branch_proc.stdout or "").strip())

    if on_branch:
        merge_proc = _run_git(repo_root, ["merge", "--ff-only", tag_ref], runner=runner)
        if merge_proc.returncode != 0:
            checkout_proc = _run_git(repo_root, ["checkout", "--quiet", tag_ref], runner=runner)
            if checkout_proc.returncode != 0:
                err = (checkout_proc.stderr or merge_proc.stderr or "").strip()
                return (False, f"[WARN] 切换到版本 {target_tag} 失败：{err or checkout_proc.returncode}", None)
    else:
        checkout_proc = _run_git(repo_root, ["checkout", "--quiet", tag_ref], runner=runner)
        if checkout_proc.returncode != 0:
            err = (checkout_proc.stderr or checkout_proc.stdout or "").strip()
            return (False, f"[WARN] 切换到版本 {target_tag} 失败：{err or checkout_proc.returncode}", None)

    req_path = repo_root / "requirements.txt"
    return (True, "", req_path if req_path.is_file() else None)


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract a zip archive while rejecting path traversal (zip-slip) entries."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            target = (dest_root / member.filename).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(f"Refusing unsafe zip member path: {member.filename!r}") from exc
        archive.extractall(dest_root)


def _should_preserve_existing_file(rel_posix: str) -> bool:
    if rel_posix in PRESERVED_SUITE_RELPATHS:
        return True
    return rel_posix == PRESERVED_SUITE_DIR_PREFIX or rel_posix.startswith(f"{PRESERVED_SUITE_DIR_PREFIX}/")


def _locate_extracted_suite(extract_dir: Path) -> tuple[Path | None, Path | None]:
    direct = extract_dir / "ZZZ_Desktop"
    if direct.is_dir():
        return direct, extract_dir
    for child in extract_dir.iterdir():
        if child.is_dir() and (child / "ZZZ_Desktop").is_dir():
            return child / "ZZZ_Desktop", child
    return None, None


def _apply_zip_update(
    suite_dir: Path,
    zipball_url: str,
    target_tag: str,
    *,
    current_version: str = "0.0.0",
    opener: Any | None = None,
    timeout: float = 60.0,
    on_requirements: Callable[[Path], tuple[bool, str]] | None = None,
) -> tuple[bool, str, tuple[bool, str] | None]:
    try:
        validated_url = _validate_https_download_url(zipball_url)
    except ValueError as exc:
        return (False, f"[WARN] {exc}", None)

    http_opener = opener if opener is not None else urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        validated_url,
        headers=_github_headers(current_version, accept="application/vnd.github+json"),
    )

    with tempfile.TemporaryDirectory(prefix="zzz_fairy_update_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        zip_path = tmp_dir / "release.zip"
        extract_dir = tmp_dir / "extracted"

        try:
            with http_opener.open(req, timeout=timeout) as resp:
                with zip_path.open("wb") as out_file:
                    shutil.copyfileobj(resp, out_file)
        except Exception as exc:
            return (False, f"[WARN] 下载官方更新包失败：{exc}", None)

        try:
            safe_extract_zip(zip_path, extract_dir)
        except (ValueError, zipfile.BadZipFile, OSError) as exc:
            return (False, f"[WARN] 解压更新包失败：{exc}", None)

        src_suite, repo_root = _locate_extracted_suite(extract_dir)
        if src_suite is None or repo_root is None:
            return (False, "[WARN] 更新包中未找到 ZZZ_Desktop 目录，已取消更新。", None)

        target_suite = Path(suite_dir)
        target_suite.mkdir(parents=True, exist_ok=True)
        for src_path in src_suite.rglob("*"):
            if src_path.is_dir():
                continue
            rel = src_path.relative_to(src_suite)
            rel_posix = rel.as_posix()
            dst_path = target_suite / rel
            if dst_path.exists() and _should_preserve_existing_file(rel_posix):
                continue
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst_path)

        version_file = target_suite / "@Resources" / "VERSION"
        norm_tag = normalize_version(target_tag)
        if norm_tag:
            existing_ver = get_local_version(version_file) if version_file.is_file() else ""
            if normalize_version(existing_ver).lower() != norm_tag.lower():
                fairy_backend.atomic_write_text(version_file, f"{norm_tag}\n")

        pip_result: tuple[bool, str] | None = None
        req_path = repo_root / "requirements.txt"
        if on_requirements is not None and req_path.is_file():
            pip_result = on_requirements(req_path)

        return (True, "", pip_result)


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _acquire_update_lock(lock_path: Path) -> bool:
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            existing_pid = int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            existing_pid = -1
        if existing_pid > 0 and existing_pid != os.getpid() and _is_pid_alive(existing_pid):
            return False
    try:
        path.write_text(str(os.getpid()), encoding="utf-8")
        return True
    except OSError:
        return False


def _release_update_lock(lock_path: Path) -> None:
    path = Path(lock_path)
    try:
        if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink(missing_ok=True)
    except OSError:
        pass


class _DefaultWakeController:
    def __init__(
        self,
        *,
        rainmeter_exe: str | None,
        ring_config: str | None,
        terminal_config: str | None,
        output_path: Path,
        notify_rainmeter: bool,
    ) -> None:
        self._rainmeter_exe = rainmeter_exe
        self._ring_config = ring_config
        self._terminal_config = terminal_config
        self._output_path = output_path
        self._notify_rainmeter = notify_rainmeter

    def is_running(self) -> bool:
        try:
            import fairy_voice

            return fairy_voice.get_running_listener_pid() is not None
        except Exception:
            return False

    def stop(self) -> None:
        try:
            import fairy_voice

            fairy_voice.stop_listener(
                rainmeter_exe=self._rainmeter_exe,
                terminal_config=self._terminal_config,
                output_path=self._output_path,
                notify_rainmeter=self._notify_rainmeter,
            )
        except Exception:
            pass

    def start(self) -> None:
        try:
            import fairy_voice

            forwarded: list[str] = []
            if self._rainmeter_exe:
                forwarded.extend(["--rainmeter-exe", self._rainmeter_exe])
            if self._ring_config and self._ring_config != fairy_backend.DEFAULT_RING_CONFIG:
                forwarded.extend(["--ring-config", self._ring_config])
            if self._terminal_config and self._terminal_config != fairy_backend.DEFAULT_TERMINAL_CONFIG:
                forwarded.extend(["--terminal-config", self._terminal_config])
            if not self._notify_rainmeter:
                forwarded.append("--no-rainmeter")
            fairy_voice.toggle_listener(
                forwarded_args=forwarded,
                rainmeter_exe=self._rainmeter_exe,
                terminal_config=self._terminal_config,
                output_path=self._output_path,
                notify_rainmeter=self._notify_rainmeter,
            )
        except Exception:
            pass


def perform_update(
    *,
    repo: str | None = None,
    version_path: Path | None = None,
    suite_dir: Path | None = None,
    state_path: Path | None = None,
    output_path: Path | None = None,
    lock_path: Path | None = None,
    rainmeter_exe: str | None = None,
    ring_config: str | None = fairy_backend.DEFAULT_RING_CONFIG,
    terminal_config: str | None = fairy_backend.DEFAULT_TERMINAL_CONFIG,
    notify_rainmeter: bool = True,
    refresh_skins: bool = True,
    install_deps: bool = True,
    force: bool = False,
    on_progress: Callable[[str], None] | None = None,
    check_fn: Callable[..., UpdateCheckResult] | None = None,
    git_runner: Callable[..., Any] | None = None,
    opener: Any | None = None,
    pip_runner: Callable[..., Any] | None = None,
    wake_controller: Any | None = None,
    verbose: bool = False,
) -> UpdateApplyResult:
    """Safely update ZZZ Desktop to the latest official GitHub Release."""
    resolved_suite = Path(suite_dir) if suite_dir is not None else SUITE_DIR
    resolved_version_path = (
        Path(version_path) if version_path is not None else (resolved_suite / "@Resources" / "VERSION")
    )
    resolved_state_path = resolve_update_state_path(state_path)
    target_output = Path(output_path) if output_path is not None else fairy_backend.DEFAULT_OUTPUT_PATH
    resolved_lock = Path(lock_path) if lock_path is not None else DEFAULT_UPDATE_LOCK_PATH
    previous_version = get_local_version(resolved_version_path)

    def _emit_progress(msg: str) -> None:
        fairy_backend._log_verbose(verbose, msg)
        if on_progress is not None:
            on_progress(msg)
        else:
            try:
                fairy_backend.atomic_write_text(target_output, msg)
            except OSError:
                pass
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_terminal(rainmeter_exe, terminal_config)

    if not _acquire_update_lock(resolved_lock):
        return UpdateApplyResult(
            ok=False,
            updated=False,
            previous_version=previous_version,
            new_version=previous_version,
            mode="none",
            message="[WARN] 已有更新任务正在进行中，请稍候。",
        )

    wake = (
        wake_controller
        if wake_controller is not None
        else _DefaultWakeController(
            rainmeter_exe=rainmeter_exe,
            ring_config=ring_config,
            terminal_config=terminal_config,
            output_path=target_output,
            notify_rainmeter=notify_rainmeter,
        )
    )
    wake_was_running = False
    try:
        checker = check_for_update if check_fn is None else check_fn
        check_res = checker(
            repo=repo,
            current_version=previous_version,
            version_path=resolved_version_path,
            state_path=resolved_state_path,
            force=True,
        )
        if check_res.status == "error":
            return UpdateApplyResult(
                ok=False,
                updated=False,
                previous_version=previous_version,
                new_version=previous_version,
                mode="none",
                message=f"[WARN] 检查更新失败：{check_res.error or '未知错误'}",
            )
        if check_res.status == "no_release" or check_res.release is None:
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_update_state(
                    rainmeter_exe, terminal_config, available=False, latest_version=""
                )
            return UpdateApplyResult(
                ok=True,
                updated=False,
                previous_version=previous_version,
                new_version=previous_version,
                mode="none",
                message=f"[UPDATE] 仓库暂未发布官方 Release（当前 {format_version(previous_version)}）。",
            )
        if not check_res.update_available and not force:
            if notify_rainmeter:
                fairy_backend.notify_rainmeter_update_state(
                    rainmeter_exe, terminal_config, available=False, latest_version=""
                )
            return UpdateApplyResult(
                ok=True,
                updated=False,
                previous_version=previous_version,
                new_version=previous_version,
                mode="none",
                message=f"[UPDATE] 当前已是最新官方版本 {format_version(previous_version)}。",
            )

        release = check_res.release
        target_tag = release.tag_name
        mode, target_root = detect_install_mode(resolved_suite)
        _emit_progress(f"[UPDATE] 正在升级至官方版本 {format_version(target_tag)}（模式：{mode}）...")

        wake_was_running = bool(wake.is_running())
        if wake_was_running:
            wake.stop()

        active_git_runner = subprocess.run if git_runner is None else git_runner
        active_pip_runner = subprocess.run if pip_runner is None else pip_runner
        pip_warning = ""

        if mode == "git":
            ok, err_msg, req_path = _apply_git_update(target_root, target_tag, runner=active_git_runner)
            if not ok:
                return UpdateApplyResult(
                    ok=False,
                    updated=False,
                    previous_version=previous_version,
                    new_version=previous_version,
                    mode=mode,
                    message=err_msg,
                )
            if install_deps and req_path is not None:
                pip_ok, pip_err = _install_requirements(req_path, runner=active_pip_runner)
                if not pip_ok:
                    pip_warning = f"（依赖安装警告：{pip_err}）"
        else:
            zip_url = release.zipball_url
            if not zip_url:
                resolved_repo = resolve_github_repo(repo)
                zip_url = f"https://api.github.com/repos/{resolved_repo}/zipball/{urllib.parse.quote(target_tag)}"

            def _zip_pip(req_path: Path) -> tuple[bool, str]:
                return _install_requirements(req_path, runner=active_pip_runner)

            ok, err_msg, pip_res = _apply_zip_update(
                target_root,
                zip_url,
                target_tag,
                current_version=previous_version,
                opener=opener,
                on_requirements=_zip_pip if install_deps else None,
            )
            if not ok:
                return UpdateApplyResult(
                    ok=False,
                    updated=False,
                    previous_version=previous_version,
                    new_version=previous_version,
                    mode=mode,
                    message=err_msg,
                )
            if pip_res is not None and not pip_res[0]:
                pip_warning = f"（依赖安装警告：{pip_res[1]}）"

        new_version = get_local_version(resolved_version_path)
        if normalize_version(new_version).lower() == normalize_version(previous_version).lower():
            new_version = normalize_version(target_tag) or new_version

        state = load_update_state(resolved_state_path)
        state["last_checked_at"] = time.time()
        state["latest_release"] = _release_to_dict(release)
        state["notified_version"] = target_tag
        save_update_state(resolved_state_path, state)

        if notify_rainmeter:
            fairy_backend.notify_rainmeter_update_state(
                rainmeter_exe,
                terminal_config,
                available=False,
                latest_version="",
            )

        msg = (
            f"[UPDATE] 已从 {format_version(previous_version)} 更新至 "
            f"{format_version(new_version)}（{mode}）。{pip_warning}".strip()
        )
        if refresh_skins and notify_rainmeter:
            fairy_backend.notify_rainmeter_refresh(rainmeter_exe, ring_config, terminal_config)

        return UpdateApplyResult(
            ok=True,
            updated=True,
            previous_version=previous_version,
            new_version=new_version,
            mode=mode,
            message=msg,
            needs_refresh=True,
        )
    finally:
        if wake_was_running:
            wake.start()
        _release_update_lock(resolved_lock)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ZZZ Desktop official GitHub Releases updater")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Force-check GitHub Releases and report result")
    mode.add_argument("--check-quiet", action="store_true", help="Cached check; update badge and notify once")
    mode.add_argument("--update", action="store_true", help="Update ZZZ Desktop to latest official GitHub Release")
    mode.add_argument("--version", action="store_true", help="Print local installed version and exit")

    parser.add_argument("--repo", default=None, help=f"GitHub owner/repo slug (default: {DEFAULT_GITHUB_REPO})")
    parser.add_argument("--current-version", default=None, help="Override installed version for testing")
    parser.add_argument("--force", action="store_true", help="Apply latest release even if already on that version")
    parser.add_argument("--no-pip", action="store_true", help="Skip running pip install -r requirements.txt")
    parser.add_argument("--rainmeter-exe", default=None, help="Path to Rainmeter.exe")
    parser.add_argument("--ring-config", default=fairy_backend.DEFAULT_RING_CONFIG, help="Rainmeter config name for Fairy_Core_Ring.ini")
    parser.add_argument("--terminal-config", default=fairy_backend.DEFAULT_TERMINAL_CONFIG, help="Rainmeter config name for Fairy_Terminal.ini")
    parser.add_argument("--output", default=str(fairy_backend.DEFAULT_OUTPUT_PATH), help="Path to fairy_output.txt")
    parser.add_argument("--state-file", default=None, help="Custom path to update_state.json cache file")
    parser.add_argument("--no-rainmeter", action="store_true", help="Disable sending Rainmeter bangs")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print update diagnostics to stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    fairy_backend._configure_stdio_utf8()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    state_path = Path(args.state_file) if args.state_file else None
    output_path = Path(args.output)
    notify = not args.no_rainmeter

    if args.version:
        print(format_version(args.current_version or get_local_version()))
        return 0

    if args.update:
        result = perform_update(
            repo=args.repo,
            state_path=state_path,
            output_path=output_path,
            rainmeter_exe=args.rainmeter_exe,
            ring_config=args.ring_config,
            terminal_config=args.terminal_config,
            notify_rainmeter=notify,
            refresh_skins=False,
            install_deps=not args.no_pip,
            force=args.force,
            verbose=args.verbose,
        )
        try:
            fairy_backend.atomic_write_text(output_path, result.message)
        except OSError:
            pass
        if notify:
            fairy_backend.notify_rainmeter_terminal(args.rainmeter_exe, args.terminal_config)
            if result.updated:
                fairy_backend.notify_rainmeter_refresh(
                    args.rainmeter_exe,
                    args.ring_config,
                    args.terminal_config,
                )
            else:
                fairy_backend.notify_rainmeter_ring(
                    args.rainmeter_exe,
                    args.ring_config,
                    state=0,
                    speak_ticks=0,
                )
        if args.no_rainmeter:
            print(result.message)
        return 0 if result.ok else 1

    quiet = args.check_quiet or not args.check
    result = run_background_check(
        repo=args.repo,
        current_version=args.current_version,
        state_path=state_path,
        output_path=output_path,
        rainmeter_exe=args.rainmeter_exe,
        terminal_config=args.terminal_config,
        notify_rainmeter=notify,
        force=args.check,
        quiet=quiet,
        verbose=args.verbose,
    )
    if args.no_rainmeter:
        print(format_check_reply(result))
    return 0 if result.status != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
