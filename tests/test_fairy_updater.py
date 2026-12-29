"""Unit tests for ZZZ_Desktop/@Resources/fairy_updater.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.error
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
UPDATER_PATH = REPO_ROOT / "ZZZ_Desktop" / "@Resources" / "fairy_updater.py"


def _load_updater():
    spec = importlib.util.spec_from_file_location("fairy_updater", UPDATER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fairy_updater"] = module
    spec.loader.exec_module(module)
    return module


updater = _load_updater()


class _FakeHttpResponse:
    def __init__(self, body: bytes, *, status: int = 200, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler
        self.requests: list = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        return self._handler(req, timeout)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


def _make_release(tag: str = "v0.3.0", *, zipball_url: str = "") -> updater.ReleaseInfo:
    return updater.ReleaseInfo(
        tag_name=tag,
        name=f"Release {tag}",
        body="Notes",
        html_url=f"https://github.com/Heliopoliz/zzzdesktop/releases/tag/{tag}",
        zipball_url=zipball_url or f"https://api.github.com/repos/Heliopoliz/zzzdesktop/zipball/{tag}",
        published_at="2026-12-28T00:00:00Z",
    )


class VersionParsingTests(unittest.TestCase):
    def test_parse_format_and_compare_versions(self):
        self.assertEqual(updater.format_version("0.2.0"), "v0.2.0")
        self.assertEqual(updater.format_version("v0.2.0"), "v0.2.0")
        self.assertEqual(updater.format_version("V1.0.0"), "v1.0.0")
        self.assertEqual(updater.format_version(""), "")

        self.assertTrue(updater.is_newer_version("0.2.0", "0.1.0"))
        self.assertTrue(updater.is_newer_version("0.10.0", "0.2.0"))
        self.assertTrue(updater.is_newer_version("v0.1.0", "v0.1-checkpoint-1"))
        self.assertTrue(updater.is_newer_version("v0.2.0", "v0.1-checkpoint-1"))
        self.assertFalse(updater.is_newer_version("v0.2.0", "0.2.0"))
        self.assertFalse(updater.is_newer_version("v1.0", "1.0.0"))
        self.assertFalse(updater.is_newer_version("0.1.9", "0.2.0"))

    def test_resolve_github_repo_validation(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(updater.resolve_github_repo(), "Heliopoliz/zzzdesktop")
        self.assertEqual(updater.resolve_github_repo("Owner/Repo_1.2"), "Owner/Repo_1.2")

        for bad in ("https://github.com/a/b", "a/b;calc", "../evil", "onlyname", "a/b/c"):
            with self.assertRaises(ValueError):
                updater.resolve_github_repo(bad)


class GitHubReleaseCheckTests(unittest.TestCase):
    def test_fetch_latest_release_200_304_404_and_draft_prerelease(self):
        payload = json.dumps(
            {
                "tag_name": "v0.3.0",
                "name": "v0.3.0",
                "body": "Updates",
                "html_url": "https://github.com/Heliopoliz/zzzdesktop/releases/tag/v0.3.0",
                "zipball_url": "https://api.github.com/repos/Heliopoliz/zzzdesktop/zipball/v0.3.0",
                "published_at": "2026-12-28T10:00:00Z",
                "draft": False,
                "prerelease": False,
            }
        ).encode("utf-8")

        opener_200 = _FakeOpener(lambda _req, _t: _FakeHttpResponse(payload, status=200, headers={"ETag": '"etag-1"'}))
        status, rel, etag = updater.fetch_latest_release(
            "Heliopoliz/zzzdesktop",
            current_version="0.2.0",
            opener=opener_200,
        )
        self.assertEqual(status, "ok")
        self.assertIsNotNone(rel)
        self.assertEqual(rel.tag_name, "v0.3.0")
        self.assertEqual(etag, '"etag-1"')

        def raise_304(_req, _t):
            raise urllib.error.HTTPError("https://api.github.com/...", 304, "Not Modified", None, None)

        status_304, rel_304, etag_304 = updater.fetch_latest_release(
            "Heliopoliz/zzzdesktop",
            current_version="0.2.0",
            etag='"etag-1"',
            opener=_FakeOpener(raise_304),
        )
        self.assertEqual((status_304, rel_304, etag_304), ("not_modified", None, '"etag-1"'))

        def raise_404(_req, _t):
            raise urllib.error.HTTPError("https://api.github.com/...", 404, "Not Found", None, None)

        status_404, rel_404, etag_404 = updater.fetch_latest_release(
            "Heliopoliz/zzzdesktop",
            current_version="0.2.0",
            opener=_FakeOpener(raise_404),
        )
        self.assertEqual((status_404, rel_404, etag_404), ("no_release", None, None))

        for field in ("draft", "prerelease"):
            body = json.dumps({"tag_name": "v0.9.0", field: True}).encode("utf-8")
            st, r, _ = updater.fetch_latest_release(
                "Heliopoliz/zzzdesktop",
                current_version="0.2.0",
                opener=_FakeOpener(lambda _req, _t, b=body: _FakeHttpResponse(b, status=200)),
            )
            self.assertEqual(st, "no_release")
            self.assertIsNone(r)

    def test_check_for_update_caches_with_ttl_and_handles_304(self):
        rel = _make_release("v0.3.0")
        calls: list[str | None] = []

        def fake_fetcher(_repo, *, current_version, etag):
            calls.append(etag)
            if len(calls) == 1:
                return ("ok", rel, '"etag-abc"')
            return ("not_modified", None, etag)

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "update_state.json"

            first = updater.check_for_update(
                current_version="0.2.0",
                state_path=state_path,
                interval_seconds=1800,
                now_fn=lambda: 1000.0,
                release_fetcher=fake_fetcher,
            )
            self.assertEqual(first.status, "update_available")
            self.assertTrue(first.update_available)
            self.assertFalse(first.from_cache)
            self.assertEqual(calls, [None])

            cached = updater.check_for_update(
                current_version="0.2.0",
                state_path=state_path,
                interval_seconds=1800,
                now_fn=lambda: 1500.0,
                release_fetcher=fake_fetcher,
            )
            self.assertTrue(cached.from_cache)
            self.assertTrue(cached.update_available)
            self.assertEqual(calls, [None])

            refreshed = updater.check_for_update(
                current_version="0.2.0",
                state_path=state_path,
                interval_seconds=1800,
                now_fn=lambda: 3500.0,
                release_fetcher=fake_fetcher,
            )
            self.assertFalse(refreshed.from_cache)
            self.assertTrue(refreshed.update_available)
            self.assertEqual(refreshed.latest_version, "v0.3.0")
            self.assertEqual(calls, [None, '"etag-abc"'])

    def test_run_background_check_badge_and_one_time_notice(self):
        rel = _make_release("v0.3.0")
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "update_state.json"
            out_path = Path(tmp) / "fairy_output.txt"
            badge_calls: list[tuple[bool, str]] = []

            def record_badge(_exe, _cfg, *, available, latest_version=""):
                badge_calls.append((available, latest_version))

            with (
                mock.patch.object(updater.fairy_backend, "notify_rainmeter_update_state", side_effect=record_badge),
                mock.patch.object(updater.fairy_backend, "notify_rainmeter_terminal") as mock_term,
            ):
                # First detection of v0.3.0: badge ON + writes one-time terminal message
                updater.run_background_check(
                    current_version="0.2.0",
                    state_path=state_path,
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    quiet=True,
                    check_fn=lambda **_kw: updater.UpdateCheckResult(
                        status="update_available",
                        current_version="0.2.0",
                        latest_version="v0.3.0",
                        release=rel,
                        update_available=True,
                    ),
                )
                first_text = out_path.read_text(encoding="utf-8")
                self.assertIn("v0.3.0", first_text)
                self.assertEqual(badge_calls[-1], (True, "v0.3.0"))
                self.assertEqual(mock_term.call_count, 1)

                # User chatted afterward; second quiet check for same v0.3.0 keeps badge ON without overwriting chat
                out_path.write_text("普通对话回复", encoding="utf-8")
                updater.run_background_check(
                    current_version="0.2.0",
                    state_path=state_path,
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    quiet=True,
                    check_fn=lambda **_kw: updater.UpdateCheckResult(
                        status="update_available",
                        current_version="0.2.0",
                        latest_version="v0.3.0",
                        release=rel,
                        update_available=True,
                    ),
                )
                self.assertEqual(out_path.read_text(encoding="utf-8"), "普通对话回复")
                self.assertEqual(badge_calls[-1], (True, "v0.3.0"))
                self.assertEqual(mock_term.call_count, 1)

                # Once updated/up-to-date: badge clears
                updater.run_background_check(
                    current_version="0.3.0",
                    state_path=state_path,
                    output_path=out_path,
                    rainmeter_exe="Rainmeter.exe",
                    quiet=True,
                    check_fn=lambda **_kw: updater.UpdateCheckResult(
                        status="up_to_date",
                        current_version="0.3.0",
                        latest_version="v0.3.0",
                        release=rel,
                        update_available=False,
                    ),
                )
                self.assertEqual(badge_calls[-1], (False, ""))


class UpdateApplyTests(unittest.TestCase):
    def test_validate_https_download_url_and_safe_extract_zip(self):
        self.assertEqual(
            updater._validate_https_download_url("https://api.github.com/repos/a/b/zipball/v1.0.0"),
            "https://api.github.com/repos/a/b/zipball/v1.0.0",
        )
        self.assertEqual(
            updater._validate_https_download_url("https://codeload.github.com/a/b/legacy.zip/v1.0.0"),
            "https://codeload.github.com/a/b/legacy.zip/v1.0.0",
        )
        for bad in (
            "http://api.github.com/repos/a/b/zipball/v1.0.0",
            "https://evil.example.com/release.zip",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError):
                updater._validate_https_download_url(bad)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_zip = root / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("pkg/ZZZ_Desktop/@Resources/VERSION", "0.3.0\n")
            updater.safe_extract_zip(good_zip, root / "ok")
            self.assertTrue((root / "ok" / "pkg" / "ZZZ_Desktop" / "@Resources" / "VERSION").is_file())

            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            with self.assertRaises(ValueError):
                updater.safe_extract_zip(bad_zip, root / "bad")
            self.assertFalse((root / "escape.txt").exists())

    def test_perform_update_git_mode_clean_fast_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin = root / "origin.git"
            seed = root / "seed"
            clone = root / "clone"
            state_path = root / "state.json"
            out_path = root / "fairy_output.txt"
            lock_path = root / "update.lock"

            _git(root, "init", "--bare", str(origin))
            _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
            _git(root, "init", "-b", "main", str(seed))
            _git(seed, "config", "user.name", "Test User")
            _git(seed, "config", "user.email", "test@example.com")
            (seed / "ZZZ_Desktop" / "@Resources").mkdir(parents=True)
            (seed / "ZZZ_Desktop" / "@Resources" / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            (seed / "requirements.txt").write_text("google-genai>=1.0.0\n", encoding="utf-8")
            _git(seed, "add", ".")
            _git(seed, "commit", "-m", "v0.2.0")
            _git(seed, "tag", "v0.2.0")
            _git(seed, "remote", "add", "origin", str(origin))
            _git(seed, "push", "-u", "origin", "main", "--tags")

            _git(root, "clone", str(origin), str(clone))

            # Publish v0.3.0 in origin
            (seed / "ZZZ_Desktop" / "@Resources" / "VERSION").write_text("0.3.0\n", encoding="utf-8")
            (seed / "ZZZ_Desktop" / "@Resources" / "new_feature.txt").write_text("hello", encoding="utf-8")
            _git(seed, "add", ".")
            _git(seed, "commit", "-m", "v0.3.0")
            _git(seed, "tag", "v0.3.0")
            _git(seed, "push", "origin", "main", "--tags")

            pip_calls: list[list[str]] = []
            wake_events: list[str] = []

            class _FakeWake:
                def is_running(self):
                    return True

                def stop(self):
                    wake_events.append("stop")

                def start(self):
                    wake_events.append("start")

            def fake_pip(argv, **_kwargs):
                pip_calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            rel = _make_release("v0.3.0")
            with (
                mock.patch.object(updater.fairy_backend, "notify_rainmeter_update_state") as mock_badge,
                mock.patch.object(updater.fairy_backend, "notify_rainmeter_refresh") as mock_refresh,
                mock.patch.object(updater.fairy_backend, "notify_rainmeter_terminal"),
            ):
                res = updater.perform_update(
                    suite_dir=clone / "ZZZ_Desktop",
                    state_path=state_path,
                    output_path=out_path,
                    lock_path=lock_path,
                    rainmeter_exe="Rainmeter.exe",
                    notify_rainmeter=True,
                    refresh_skins=True,
                    check_fn=lambda **_kw: updater.UpdateCheckResult(
                        status="update_available",
                        current_version="0.2.0",
                        latest_version="v0.3.0",
                        release=rel,
                        update_available=True,
                    ),
                    pip_runner=fake_pip,
                    wake_controller=_FakeWake(),
                )

            self.assertTrue(res.ok)
            self.assertTrue(res.updated)
            self.assertEqual(res.mode, "git")
            self.assertEqual(res.previous_version, "0.2.0")
            self.assertEqual(res.new_version, "0.3.0")
            self.assertEqual(
                (clone / "ZZZ_Desktop" / "@Resources" / "VERSION").read_text(encoding="utf-8").strip(),
                "0.3.0",
            )
            self.assertTrue((clone / "ZZZ_Desktop" / "@Resources" / "new_feature.txt").is_file())
            self.assertEqual(len(pip_calls), 1)
            self.assertEqual(wake_events, ["stop", "start"])
            mock_badge.assert_called_once_with(
                "Rainmeter.exe",
                updater.fairy_backend.DEFAULT_TERMINAL_CONFIG,
                available=False,
                latest_version="",
            )
            mock_refresh.assert_called_once()
            self.assertFalse(lock_path.exists())

    def test_perform_update_git_mode_refuses_dirty_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _git(root, "init", "-b", "main", str(repo))
            _git(repo, "config", "user.name", "Test User")
            _git(repo, "config", "user.email", "test@example.com")
            res_dir = repo / "ZZZ_Desktop" / "@Resources"
            res_dir.mkdir(parents=True)
            ver = res_dir / "VERSION"
            ver.write_text("0.2.0\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            # Dirty tracked file
            ver.write_text("0.2.0-custom\n", encoding="utf-8")

            res = updater.perform_update(
                suite_dir=repo / "ZZZ_Desktop",
                state_path=root / "state.json",
                output_path=root / "out.txt",
                lock_path=root / "update.lock",
                notify_rainmeter=False,
                check_fn=lambda **_kw: updater.UpdateCheckResult(
                    status="update_available",
                    current_version="0.2.0-custom",
                    latest_version="v0.3.0",
                    release=_make_release("v0.3.0"),
                    update_available=True,
                ),
            )
            self.assertFalse(res.ok)
            self.assertFalse(res.updated)
            self.assertIn("未提交修改", res.message)
            self.assertEqual(ver.read_text(encoding="utf-8"), "0.2.0-custom\n")

    def test_perform_update_zip_mode_preserves_user_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suite_dir = root / "standalone" / "ZZZ_Desktop"
            res_dir = suite_dir / "@Resources"
            fonts_dir = res_dir / "Fonts"
            fonts_dir.mkdir(parents=True)
            (res_dir / "VERSION").write_text("0.2.0\n", encoding="utf-8")
            (res_dir / "fairy_apps.json").write_text('{"apps":{"mygame":["C:\\\\game.exe"]}}\n', encoding="utf-8")
            (res_dir / "fairy_output.txt").write_text("keep me", encoding="utf-8")
            (fonts_dir / "custom.ttf").write_bytes(b"USER_FONT")

            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/VERSION", "0.3.0\n")
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/fairy_apps.json", '{"apps":{}}\n')
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/fairy_output.txt", "overwrite")
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/Fonts/custom.ttf", b"DEFAULT_FONT")
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/Fonts/new.ttf", b"NEW_FONT")
                zf.writestr("Heliopoliz-zzzdesktop-abc123/ZZZ_Desktop/@Resources/new_mod.py", "# new\n")
                zf.writestr("Heliopoliz-zzzdesktop-abc123/requirements.txt", "vosk>=0.3.45\n")
            zip_bytes = zip_buf.getvalue()

            pip_calls: list[list[str]] = []
            wake_events: list[str] = []

            class _FakeWake:
                def is_running(self):
                    return True

                def stop(self):
                    wake_events.append("stop")

                def start(self):
                    wake_events.append("start")

            res = updater.perform_update(
                suite_dir=suite_dir,
                state_path=root / "state.json",
                output_path=root / "out.txt",
                lock_path=root / "update.lock",
                notify_rainmeter=False,
                check_fn=lambda **_kw: updater.UpdateCheckResult(
                    status="update_available",
                    current_version="0.2.0",
                    latest_version="v0.3.0",
                    release=_make_release("v0.3.0"),
                    update_available=True,
                ),
                opener=_FakeOpener(lambda _req, _t: _FakeHttpResponse(zip_bytes, status=200)),
                pip_runner=lambda argv, **_kw: (pip_calls.append(argv), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
                wake_controller=_FakeWake(),
            )

            self.assertTrue(res.ok)
            self.assertTrue(res.updated)
            self.assertEqual(res.mode, "zip")
            self.assertEqual((res_dir / "VERSION").read_text(encoding="utf-8").strip(), "0.3.0")
            self.assertIn("mygame", (res_dir / "fairy_apps.json").read_text(encoding="utf-8"))
            self.assertEqual((res_dir / "fairy_output.txt").read_text(encoding="utf-8"), "keep me")
            self.assertEqual((fonts_dir / "custom.ttf").read_bytes(), b"USER_FONT")
            self.assertEqual((fonts_dir / "new.ttf").read_bytes(), b"NEW_FONT")
            self.assertTrue((res_dir / "new_mod.py").is_file())
            self.assertEqual(len(pip_calls), 1)
            self.assertEqual(wake_events, ["stop", "start"])

    def test_perform_update_aborts_when_lock_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_path = root / "update.lock"
            lock_path.write_text("424242", encoding="utf-8")
            with mock.patch.object(updater, "_is_pid_alive", return_value=True):
                res = updater.perform_update(
                    suite_dir=root / "ZZZ_Desktop",
                    lock_path=lock_path,
                    notify_rainmeter=False,
                )
            self.assertFalse(res.ok)
            self.assertFalse(res.updated)
            self.assertIn("正在进行中", res.message)

    def test_cli_version_check_and_check_quiet(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = updater.main(["--version", "--current-version", "0.2.0"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "v0.2.0")

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out.txt"
            state_path = Path(tmp) / "state.json"
            fake_res = updater.UpdateCheckResult(
                status="up_to_date",
                current_version="0.2.0",
                latest_version="v0.2.0",
                release=_make_release("v0.2.0"),
                update_available=False,
            )
            out_buf = io.StringIO()
            with (
                mock.patch.object(updater, "check_for_update", return_value=fake_res),
                contextlib.redirect_stdout(out_buf),
            ):
                rc_chk = updater.main(
                    ["--check", "--no-rainmeter", "--output", str(out_path), "--state-file", str(state_path)]
                )
            self.assertEqual(rc_chk, 0)
            self.assertIn("最新官方版本", out_buf.getvalue())

            out_q = io.StringIO()
            with (
                mock.patch.object(updater, "check_for_update", return_value=fake_res),
                contextlib.redirect_stdout(out_q),
            ):
                rc_q = updater.main(
                    ["--check-quiet", "--no-rainmeter", "--output", str(out_path), "--state-file", str(state_path)]
                )
            self.assertEqual(rc_q, 0)
            self.assertIn("最新官方版本", out_q.getvalue())


if __name__ == "__main__":
    unittest.main()
