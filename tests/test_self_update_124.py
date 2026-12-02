"""#124 (ADR-0323): ``aelix --update``, the launch dialog's memory, and the restart.

What runs for each install method, that the pin reaches the installer, that an
exit status of 0 is not taken for an update until the launcher prints the
release's version, what the dialog remembers ("Skip this version", "Not now"),
which of the launch's options a restart keeps, and that ``main_sync`` acts on a
restart only after ``asyncio.run`` has returned.

Every test here fails on ``127b5ff1``: ``aelix_coding_agent.self_update`` does
not exist there, ``aelix --update`` is an unknown extension flag that starts an
agent session, and ``check_for_update`` replaces the whole cache file
(``test_a_check_keeps_what_the_dialog_remembered`` fails on that alone).

Fix round 1 (the tests marked ``R<n>`` below) pins what round 1's verify and
Codex review found in the first implementation; each says how it fails there.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

import pytest
from aelix_coding_agent import self_update as su
from aelix_coding_agent import update_check as uc
from aelix_coding_agent.update_check import InstallMethod, Release, UpdateNotice

TAG = "v9.9.9"
RELEASE = Release(version="9.9.9", tag=TAG, prerelease=False, url="https://example.invalid/r/v9.9.9")

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs sh scripts")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    agent = tmp_path / "agent"
    agent.mkdir()
    monkeypatch.setenv("AELIX_CODING_AGENT_DIR", str(agent))
    for name in ("PI_OFFLINE", "AELIX_OFFLINE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(su, "_launch", {"argv": None, "env": None, "cwd": None})
    monkeypatch.setattr(su, "_state", {"restart": None, "in_flight": None, "signalled": False})
    return agent


def _feed(version: str = "9.9.9") -> dict[str, Any]:
    entry = {"version": version, "tag": f"v{version}", "prerelease": False, "url": f"https://example.invalid/r/v{version}"}
    return {"schemaVersion": 1, "latest": entry, "latestStable": entry}


def _notice(method: InstallMethod, version: str = "9.9.9") -> UpdateNotice:
    rel = Release(version=version, tag=f"v{version}", prerelease=False, url="https://example.invalid/r")
    return UpdateNotice(current="0.1.0", release=rel, method=method, command=uc.upgrade_command(method, rel.tag))


# === what runs =============================================================


def test_an_install_sh_install_runs_the_installer_with_the_pin_in_its_own_environment() -> None:
    plan = su.plan_update(InstallMethod.INSTALL_SH, RELEASE, platform="linux")
    assert plan.refusal is None
    assert plan.command("/t/install.sh") == ["sh", "/t/install.sh"]
    assert plan.env == {"AELIX_VERSION": TAG}
    assert plan.installer_url == uc._INSTALL_SH_URL
    assert plan.display == uc.upgrade_command(InstallMethod.INSTALL_SH, TAG)


@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_an_install_ps1_install_runs_it_as_ci_does_with_a_quote_in_the_path_doubled(quote: str) -> None:
    """R10 (X10): PowerShell takes U+2018, U+2019, U+201A and U+201B for a single
    quote too; in the first implementation only the ASCII one was doubled (the four others fail)."""

    plan = su.plan_update(InstallMethod.INSTALL_PS1, RELEASE, platform="win32")
    cmd = plan.command(f"C:\\Users\\o{quote}neil\\install.ps1")
    assert cmd[:5] == ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"]
    assert cmd[5] == f"Get-Content -Raw -LiteralPath 'C:\\Users\\o{quote * 2}neil\\install.ps1' | Invoke-Expression"
    assert plan.env == {"AELIX_VERSION": TAG}
    assert plan.installer_url == uc._INSTALL_PS1_URL


_PARSE = (
    "$e = $null; $ast = [System.Management.Automation.Language.Parser]::ParseInput("
    "$env:AELIX_PS_UNDER_TEST, [ref]$null, [ref]$e); "
    "if ($e.Count) { $e | ForEach-Object { $_.ErrorId }; exit 1 }; "
    "$ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.StringConstantExpressionAst] "
    "-and $n.StringConstantType -eq 'SingleQuoted' }, $true) | ForEach-Object { $_.Value }"
)


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs pwsh to parse the command")
@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_powershell_parses_the_command_and_reads_the_path_back(tmp_path: Path, quote: str) -> None:
    """R10 (X10): the ``-Command`` string, foreground and detached, parsed by pwsh's
    own parser (nothing is run). Codex's probe of the first implementation with ``O’Neil``:
    ``TerminatorExpectedAtEndOfString``; this fails there for the four that
    are not ASCII."""

    path = f"C:\\Users\\O{quote}Neil\\AppData\\Local\\Temp\\aelix-update-x\\install.ps1"
    tmp = f"C:\\Users\\O{quote}Neil\\AppData\\Local\\Temp\\aelix-update-x"
    plan = su.plan_update(InstallMethod.INSTALL_PS1, RELEASE, platform="win32")
    for command, literals in ((plan.command(path)[5], [path]), (plan.detached_command(path, tmp)[5], [path, tmp])):
        done = subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", _PARSE],
            env={**os.environ, "AELIX_PS_UNDER_TEST": command},
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
            cwd=tmp_path,
        )
        assert done.returncode == 0, (command, done.stdout, done.stderr)
        assert done.stdout.splitlines() == literals, done.stdout


@pytest.mark.parametrize(
    ("method", "which", "argv"),
    [
        (InstallMethod.UV_TOOL, "/bin/uv", ["/bin/uv", "tool", "upgrade", "aelix"]),
        (InstallMethod.PIPX, "/bin/pipx", ["/bin/pipx", "upgrade", "aelix"]),
        (InstallMethod.PIP, None, ["/env/bin/python", "-m", "pip", "install", "-U", "aelix"]),
    ],
)
def test_the_in_place_methods_run_their_own_upgrade(method: InstallMethod, which: str | None, argv: list[str]) -> None:
    plan = su.plan_update(method, RELEASE, platform="linux", executable="/env/bin/python", which=lambda _n: which)
    assert plan.refusal is None and plan.in_place
    assert plan.command() == argv
    assert plan.installer_url is None and plan.env == {}


@pytest.mark.parametrize(
    ("method", "platform", "words"),
    [
        (InstallMethod.CHECKOUT, "linux", "source checkout; update it with git"),
        (InstallMethod.UNKNOWN, "linux", "cannot tell how it was installed, so it runs no update; the release: https://example.invalid/r/v9.9.9"),
        (InstallMethod.INSTALL_SH, "win32", "cannot be updated on win32"),
        (InstallMethod.INSTALL_PS1, "linux", "cannot be updated on linux"),
        (InstallMethod.UV_TOOL, "win32", "close every aelix, then run: uv tool upgrade aelix"),
        (InstallMethod.PIPX, "win32", "close every aelix, then run: pipx upgrade aelix"),
        (InstallMethod.PIP, "win32", "close every aelix, then run: pip install -U aelix"),
    ],
)
def test_what_cannot_run_here_is_refused_with_what_to_do(method: InstallMethod, platform: str, words: str) -> None:
    plan = su.plan_update(method, RELEASE, platform=platform, which=lambda _n: "/bin/x")
    assert plan.refusal is not None and words in plan.refusal
    assert plan.command() == []


def test_a_missing_tool_is_refused_with_the_command_to_run() -> None:
    plan = su.plan_update(InstallMethod.UV_TOOL, RELEASE, platform="darwin", which=lambda _n: None)
    assert plan.refusal == "uv is not on PATH; run: uv tool upgrade aelix"


@pytest.mark.parametrize("method", [InstallMethod.INSTALL_SH, InstallMethod.UV_TOOL])
@pytest.mark.parametrize(
    "tag", ["v9; rm -rf ~", "stable", "v9.9.8", "9.9.9", "vv9.9.9"], ids=["shell", "moving", "downgrade", "no-v", "two-v"]
)
def test_a_tag_that_does_not_name_the_version_runs_nothing(method: InstallMethod, tag: str) -> None:
    """R8 (X1): run nothing unless the tag is ``v`` + the version. In the first implementation
    ``stable`` and ``v9.9.8`` (a downgrade) planned the installer, and a uv tool
    install ran whatever the tag said."""

    bad = Release(version="9.9.9", tag=tag, prerelease=False, url="https://example.invalid/x")
    plan = su.plan_update(method, bad, platform="linux", which=lambda _n: "/bin/uv")
    assert plan.refusal is not None and "does not name version 9.9.9" in plan.refusal
    assert plan.command() == []


def test_a_tag_spelled_as_the_tags_are_names_its_version() -> None:
    beta = Release(version="0.2.0b1", tag="v0.2.0-beta.1", prerelease=True, url="https://example.invalid/b")
    assert su.plan_update(InstallMethod.INSTALL_SH, beta, platform="linux").refusal is None


def _stub_installer(monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    def fetch(_url: str, dest: Path, **_kw: Any) -> Path:
        dest.write_text(body, encoding="utf-8")
        return dest

    monkeypatch.setattr(su, "fetch_installer", fetch)


@posix_only
def test_the_pin_reaches_the_installer_that_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = tmp_path / "seen"
    _stub_installer(monkeypatch, f'printf "%s" "$AELIX_VERSION" > "{seen}"\n')
    plan = su.plan_update(InstallMethod.INSTALL_SH, RELEASE)
    assert su.run_plan_foreground(plan)[:3] == (0, None, False)
    assert seen.read_text() == TAG


@posix_only
def test_an_installer_that_fails_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_installer(monkeypatch, "exit 3\n")
    assert su.run_plan_foreground(su.plan_update(InstallMethod.INSTALL_SH, RELEASE))[:2] == (3, "the update exited 3")


def test_a_failed_download_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetch(*_a: Any, **_k: Any) -> Path:
        raise OSError("no route")

    monkeypatch.setattr(su, "fetch_installer", fetch)
    status, why, *_ = su.run_plan_foreground(su.plan_update(InstallMethod.INSTALL_SH, RELEASE, platform="linux"))
    assert status == 1 and why == "the installer could not be downloaded: no route"


class _Resp:
    def __init__(self, body: bytes, url: str) -> None:
        self._body, self.url = body, url

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self, n: int) -> bytes:
        return self._body[:n]


@pytest.mark.parametrize(
    ("body", "final", "error"),
    [
        (b"x" * (su.MAX_INSTALLER_BYTES + 1), "https://h/i.sh", "larger than 1 MiB"),
        (b"  \n", "https://h/i.sh", "was empty"),
        (b"echo hi", "http://h/i.sh", "non-HTTPS"),
    ],
    # Short ids: pytest puts the test id in PYTEST_CURRENT_TEST, which Windows caps
    # at 32,767 characters, and the 1 MiB body made the first id longer (CI: setup
    # and teardown errors on all four windows-latest jobs, and each 1 MiB line of
    # the report held the runner past the job's time limit).
    ids=["over-the-cap", "empty", "plain-http"],
)
def test_the_installer_download_is_https_and_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes, final: str, error: str
) -> None:
    class _Opener:
        def open(self, _req: Any, timeout: float) -> _Resp:
            return _Resp(body, final)

    monkeypatch.setattr(su.urllib.request, "build_opener", lambda *_a: _Opener())
    with pytest.raises(ValueError, match=error):
        su.fetch_installer("https://h/i.sh", tmp_path / "i.sh")
    assert not (tmp_path / "i.sh").exists()
    with pytest.raises(ValueError, match="not https"):
        su.fetch_installer("http://h/i.sh", tmp_path / "i.sh")


def test_an_installer_of_exactly_the_cap_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _Opener:
        def open(self, _req: Any, timeout: float) -> _Resp:
            return _Resp(b"#" * su.MAX_INSTALLER_BYTES, "https://h/i.sh")

    monkeypatch.setattr(su.urllib.request, "build_opener", lambda *_a: _Opener())
    assert su.fetch_installer("https://h/i.sh", tmp_path / "i.sh").stat().st_size == su.MAX_INSTALLER_BYTES


def test_a_redirect_through_plain_http_is_refused_even_when_it_ends_on_https(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R14 (X14): an opener that honours its handlers. https -> http -> https ends
    on an https URL, so only ``_HttpsOnlyRedirect`` sees the plain hop; Codex
    removed it from ``build_opener`` in the first implementation and the old test stayed green."""

    def build_opener(*handlers: Any) -> Any:
        redirectors = [h() if isinstance(h, type) else h for h in handlers]
        redirectors = [h for h in redirectors if isinstance(h, urllib.request.HTTPRedirectHandler)]

        class _Following:
            def open(self, req: Any, timeout: float) -> _Resp:
                url = req.full_url
                for hop in ("http://mirror.invalid/i.sh", "https://h/final/i.sh"):
                    for handler in redirectors:
                        handler.redirect_request(req, cast(Any, None), 302, "Found", cast(Any, {}), hop)
                    url = hop
                return _Resp(b"echo installed\n", url)

        return _Following()

    monkeypatch.setattr(su.urllib.request, "build_opener", build_opener)
    with pytest.raises(ValueError, match="insecure redirect"):
        su.fetch_installer("https://h/i.sh", tmp_path / "i.sh")
    assert not (tmp_path / "i.sh").exists()


# === the dialog's memory ===================================================


def test_two_writers_never_share_a_temporary_file(_isolated: Path) -> None:
    """R12 (X12): in the first implementation every write went through ``update_check.json.tmp``;
    a directory in that place (a stand-in for the other writer's file) made the
    write fail and the answer was lost. Each write now has a temporary file of its own."""

    (_isolated / "update_check.json.tmp").mkdir()
    su.skip_version("9.9.9", _isolated)
    assert uc.read_cache(_isolated)["skipped_version"] == "9.9.9"
    assert sorted(p.name for p in _isolated.iterdir()) == ["update_check.json", "update_check.json.tmp"]


def test_a_check_keeps_what_the_dialog_remembered(_isolated: Path) -> None:
    uc.write_cache({"skipped_version": "9.9.9", "deferred": {"version": "9.9.9", "at": 5.0}}, _isolated)
    uc.check_for_update(current_version="0.1.0", fetch=lambda: _feed(), now=10_000_000.0, agent_dir=_isolated)
    cache = json.loads((_isolated / "update_check.json").read_text(encoding="utf-8"))
    assert cache["skipped_version"] == "9.9.9", cache
    assert cache["deferred"] == {"version": "9.9.9", "at": 5.0}
    assert cache["last_checked_at"] == 10_000_000.0


@pytest.mark.parametrize(
    ("method", "platform", "kind"),
    [
        (InstallMethod.INSTALL_SH, "linux", "dialog"),
        (InstallMethod.INSTALL_SH, "darwin", "dialog"),
        (InstallMethod.INSTALL_PS1, "win32", "dialog"),
        (InstallMethod.UV_TOOL, "linux", "dialog"),
        (InstallMethod.PIPX, "darwin", "dialog"),
        (InstallMethod.PIP, "linux", "dialog"),
        (InstallMethod.UV_TOOL, "win32", "line"),
        (InstallMethod.PIP, "win32", "line"),
        (InstallMethod.CHECKOUT, "linux", "line"),
        (InstallMethod.UNKNOWN, "darwin", "line"),
    ],
)
def test_the_dialog_asks_only_where_an_update_can_run(method: InstallMethod, platform: str, kind: str) -> None:
    assert su.offer_kind(_notice(method), {}, 100.0, platform=platform, which=lambda _n: "/bin/x") == kind


@pytest.mark.parametrize(
    ("notice", "why"),
    [
        (_notice(InstallMethod.UV_TOOL), "uv is not on PATH"),
        (_notice(InstallMethod.PIPX), "pipx is not on PATH"),
        (
            UpdateNotice(
                current="0.1.0",
                release=Release(version="9.9.9", tag="bad tag", prerelease=False, url="https://example.invalid/r"),
                method=InstallMethod.INSTALL_SH,
                command=None,
            ),
            "does not name version",
        ),
    ],
    ids=["uv-missing", "pipx-missing", "bad-tag"],
)
def test_the_plan_is_made_before_anything_is_offered(notice: UpdateNotice, why: str) -> None:
    """R7 (X8): "Update now" is offered only when its plan can run. In the first implementation
    all three got the dialog, and the plan was made only after the answer."""

    kind, plan = su.offer_for(notice, {}, 100.0, platform="linux", which=lambda _n: None)
    assert kind == "line"
    assert plan.refusal is not None and why in plan.refusal


def test_skip_and_not_now_compare_versions_as_releases(_isolated: Path) -> None:
    """R12 (X12): ``0.2.0-beta.1`` is ``0.2.0b1``; in the first implementation a raw string
    compare asked again about the version the user skipped."""

    beta = UpdateNotice(
        current="0.1.0b1",
        release=Release(version="0.2.0b1", tag="v0.2.0-beta.1", prerelease=True, url="https://example.invalid/b"),
        method=InstallMethod.INSTALL_SH,
        command="x",
    )
    assert su.offer_kind(beta, {"skipped_version": "0.2.0-beta.1"}, 10.0, platform="linux") == "none"
    deferred = {"deferred": {"version": "0.2.0-beta.1", "at": 5.0}}
    assert su.offer_kind(beta, deferred, 10.0, platform="linux") == "line"
    assert su.offer_kind(beta, {"skipped_version": "0.2.0b2"}, 10.0, platform="linux") == "dialog"


def test_a_skipped_version_never_asks_and_a_newer_one_does(_isolated: Path) -> None:
    su.skip_version("9.9.9")
    cache = uc.read_cache()
    assert su.offer_kind(_notice(InstallMethod.INSTALL_SH), cache, 1e9, platform="linux") == "none"
    assert su.offer_kind(_notice(InstallMethod.INSTALL_SH, "9.9.10"), cache, 1e9, platform="linux") == "dialog"


def test_not_now_asks_again_after_one_check_interval_and_never_sooner(_isolated: Path) -> None:
    """NEVER NAGS: once a day at most per version (the lead's suggestion, pinned)."""

    t0 = 1_000_000.0
    su.defer_version("9.9.9", t0)
    cache = uc.read_cache()
    notice = _notice(InstallMethod.INSTALL_SH)
    assert uc.CHECK_INTERVAL_S == 24 * 60 * 60
    assert su.offer_kind(notice, cache, t0, platform="linux") == "line"
    assert su.offer_kind(notice, cache, t0 + uc.CHECK_INTERVAL_S - 1, platform="linux") == "line"
    assert su.offer_kind(notice, cache, t0 + uc.CHECK_INTERVAL_S, platform="linux") == "dialog"
    assert su.offer_kind(_notice(InstallMethod.INSTALL_SH, "9.9.10"), cache, t0, platform="linux") == "dialog"
    assert su.offer_kind(notice, cache, t0 - 5, platform="linux") == "dialog", "a clock that went back asks"


# === what a restart keeps ==================================================


@pytest.mark.parametrize(
    ("argv", "kept"),
    [
        (["-c"], []),
        (["--continue", "--approve", "-e", "ext.py"], ["--approve", "-e", "ext.py"]),
        (["--resume", "abc", "--offline"], ["--offline"]),
        (["-r", "--offline"], ["--offline"]),
        (["--session", "old.jsonl", "--fork", "x", "--no-session"], []),
        (["--model", "m", "--provider", "p", "--thinking", "high", "--models", "a,b"], ["--models", "a,b"]),
        (["--permission-mode", "plan", "hello there", "@notes.md"], ["--permission-mode", "plan"]),
        (["--ext-flag", "v", "--agent", "rev", "--", "--model", "x"], ["--ext-flag", "v", "--agent", "rev"]),
        (["-", "--approve"], ["--approve"]),
        (["-p", "hi", "--export", "out.html", "--list-models", "gpt", "--update", "--approve"], ["--approve"]),
    ],
)
def test_a_restart_keeps_the_options_that_configure_the_run(argv: list[str], kept: list[str]) -> None:
    assert su.restart_argv(argv, "/s/a.jsonl") == [*kept, "--session", "/s/a.jsonl"]


def test_a_typed_api_key_keeps_the_model_it_was_typed_for() -> None:
    argv = ["--provider", "p", "--model", "m", "--api-key", "k", "--thinking", "low"]
    assert su.restart_argv(argv, None) == argv


def test_with_no_saved_session_the_restart_opens_a_new_one() -> None:
    assert su.restart_argv(["-c", "--approve"], None) == ["--approve"]
    assert su.restart_argv(["--no-session", "--approve"], None) == ["--no-session", "--approve"], (
        "a --no-session launch restarted into a saved session"
    )


def test_a_resume_from_a_no_session_launch_reopens_that_session() -> None:
    assert su.restart_argv(["--no-session"], "/s/b.jsonl") == ["--session", "/s/b.jsonl"]


def test_the_restart_runs_the_model_and_thinking_the_session_has_now() -> None:
    """R3 (F3, X5): read from the runtime when the restart is settled. In
    the first implementation ``--no-session --model X`` restarted as ``--no-session``: no
    model (live T9: ``model: unknown``)."""

    argv = ["--no-session", "--model", "openai/gpt-x", "--provider", "openrouter", "--thinking", "off"]
    assert su.restart_argv(argv, None, model=("openrouter", "openai/gpt-y"), thinking="high") == [
        "--no-session", "--provider", "openrouter", "--model", "openai/gpt-y", "--thinking", "high",
    ]
    assert su.restart_argv(["-c"], "/s/a.jsonl", model=("p", "m"), thinking="bogus") == [
        "--provider", "p", "--model", "m", "--session", "/s/a.jsonl",
    ]
    typed = ["--provider", "p", "--model", "m", "--api-key", "k"]
    assert su.restart_argv(typed, None, model=("q", "n"), thinking="high") == typed, "a typed key keeps its model"
    after_dashes = ["--model", "m", "--", "--api-key", "k"]
    assert su.restart_argv(after_dashes, None, model=("p", "n")) == ["--provider", "p", "--model", "n"], (
        "an --api-key after -- is a message, not a key"
    )


def test_a_relative_path_option_is_made_absolute_against_the_launch_cwd(tmp_path: Path) -> None:
    """R3 (X5): the restart runs in the session's cwd, which ``/resume`` can change.
    In the first implementation ``--session-dir rel`` was kept as written."""

    (tmp_path / "ext.py").write_text("", encoding="utf-8")
    argv = ["--session-dir", "rel/s", "-e", "ext.py", "-e", "npm:some-ext", "--system-prompt-file", "p.md", "--theme", "dark"]
    assert su.restart_argv(argv, None, launch_cwd=str(tmp_path)) == [
        "--session-dir", str(tmp_path / "rel" / "s"),
        "-e", str(tmp_path / "ext.py"),
        "-e", "npm:some-ext",
        "--system-prompt-file", str(tmp_path / "p.md"),
        "--theme", "dark",
    ]
    absolute = str(tmp_path / "abs")
    assert su.restart_argv(["--session-dir", absolute], None, launch_cwd="/elsewhere") == ["--session-dir", absolute]
    # F16 N29: a value starting with ``~`` is left for the new aelix to expand.
    assert su.restart_argv(["--session-dir", "~/s"], None, launch_cwd=str(tmp_path)) == ["--session-dir", "~/s"]


def test_a_printed_argv_is_quoted_and_never_shows_an_api_key() -> None:
    """R3 (X5): in the first implementation the "could not start" line printed ``--api-key``'s value."""

    shown = su.shown_argv(["aelix", "--api-key", "sk-secret", "--api-key=sk-two", "--session", "/s/a b.jsonl"])
    assert "sk-secret" not in shown and "sk-two" not in shown
    assert shown == "aelix --api-key REDACTED --api-key=REDACTED --session '/s/a b.jsonl'"


def test_the_restart_line_when_the_launcher_is_gone_hides_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _tty(monkeypatch)

    def execve(*_a: Any) -> None:
        raise FileNotFoundError(2, "No such file or directory")

    request = su.RestartRequest("/gone/aelix", ("--api-key", "sk-secret", "--session", "/s/a b.jsonl"))
    assert su.restart(request, platform="linux", execve=execve) == 1
    err = capsys.readouterr().err
    assert "sk-secret" not in err
    assert "run: aelix --api-key REDACTED --session '/s/a b.jsonl'" in err


# === aelix --update ========================================================


def _launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str) -> Path:
    """A stand-in launcher named ``aelix`` that prints the version in a file."""

    state = tmp_path / "installed"
    state.write_text(version, encoding="utf-8")
    exe = tmp_path / "bin" / "aelix"
    exe.parent.mkdir()
    exe.write_text(f'#!/bin/sh\ncat "{state}"\n', encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(sys, "argv", [str(exe)])
    return state


def _version(monkeypatch: pytest.MonkeyPatch, version: str = "0.1.0") -> None:
    import aelix_coding_agent.cli.config as config

    monkeypatch.setattr(config, "VERSION", version)


def test_update_goes_alone(capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[int] = []
    for argv in (["--update", "-p", "hi"], ["--update", "--mode", "rpc"], ["--update", "--", "x"]):
        assert su.run_cli(argv, fetch=lambda: calls.append(1)) == 2
    assert calls == []
    assert "aelix --update runs on its own" in capsys.readouterr().err


def test_update_offline_fetches_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("AELIX_OFFLINE", "1")
    calls: list[int] = []
    assert su.run_cli(["--update"], fetch=lambda: calls.append(1)) == 1
    assert calls == [] and "offline" in capsys.readouterr().err


@pytest.mark.parametrize(
    "feed",
    [
        {},
        {"latest": {"version": "future", "tag": "vfuture", "url": "https://example.invalid/f"}},
        {"latest": {"version": "0.1.2", "tag": "v0.1.0", "url": "https://example.invalid/d"}},
        {"latest": {"version": "0.1.2", "tag": "stable", "url": "https://example.invalid/s"}},
    ],
    ids=["empty", "future", "downgrade-tag", "stable-tag"],
)
def test_a_feed_with_no_usable_release_is_not_up_to_date(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], feed: dict[str, Any]
) -> None:
    """R8 (X1): in the first implementation ``{}`` and ``future`` printed "up to date" and exited
    0, and ``v0.1.0`` for ``0.1.2`` and ``stable`` ran the installer with that tag."""

    _version(monkeypatch, "0.1.1")
    ran: list[Any] = []
    monkeypatch.setattr(su, "run_plan_foreground", lambda plan: ran.append(plan))
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: InstallMethod.INSTALL_SH)
    assert su.run_cli(["--update"], fetch=lambda: feed) == 1
    out = capsys.readouterr()
    assert ran == [] and out.out == ""
    assert "could not read the release feed" in out.err and "names no release" in out.err


def test_a_prerelease_is_one_by_its_version_not_by_the_feeds_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R8 (X1): ``0.2.0b1`` marked ``prerelease: false`` was installed over a stable
    ``0.1.1`` in the first implementation."""

    _version(monkeypatch, "0.1.1")
    ran: list[Any] = []
    monkeypatch.setattr(su, "run_plan_foreground", lambda plan: ran.append(plan))
    entry = {"version": "0.2.0b1", "tag": "v0.2.0b1", "prerelease": False, "url": "https://example.invalid/b"}
    assert su.run_cli(["--update"], fetch=lambda: {"latest": entry}) == 0
    assert ran == []
    assert capsys.readouterr().out == "aelix 0.1.1 is up to date (the newest release is 0.2.0b1, a prerelease).\n"


def test_a_detection_that_fails_runs_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """R9 (X9): in the first implementation ``direct_url.json`` holding ``[]`` raised
    ``AttributeError`` out of ``aelix --update``."""

    _version(monkeypatch)
    direct = Path(os.environ["AELIX_CODING_AGENT_DIR"]) / "direct_url.json"
    direct.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(uc, "_dist_files", lambda: (None, direct))
    assert su.run_cli(["--update"], fetch=_feed) == 1
    assert "https://example.invalid/r/v9.9.9" in capsys.readouterr().err


def test_any_failure_while_detecting_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise PermissionError("cannot read the receipt")

    monkeypatch.setattr(uc, "_dist_files", lambda: (None, None))
    monkeypatch.setattr(uc, "_pipx_metadata", boom)
    assert uc.detect_install_method(platform="linux") is InstallMethod.UNKNOWN


def test_update_says_when_the_feed_cannot_be_read(capsys: pytest.CaptureFixture[str]) -> None:
    def boom() -> dict[str, Any]:
        raise OSError("dns")

    assert su.run_cli(["--update"], fetch=boom) == 1
    assert "could not read the release feed" in capsys.readouterr().err


def test_up_to_date_names_both_versions_and_writes_the_cache(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _version(monkeypatch, "9.9.9")
    assert su.run_cli(["--update"], fetch=_feed, now=42.0) == 0
    assert capsys.readouterr().out == "aelix 9.9.9 is up to date (the newest release is 9.9.9).\n"
    assert uc.read_cache(_isolated)["last_checked_at"] == 42.0


@pytest.mark.parametrize(
    ("method", "words"),
    [(InstallMethod.CHECKOUT, "update it with git"), (InstallMethod.UNKNOWN, "https://example.invalid/r/v9.9.9")],
)
def test_a_checkout_or_an_unknown_install_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], method: InstallMethod, words: str
) -> None:
    _version(monkeypatch)
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: method)
    assert su.run_cli(["--update"], fetch=_feed) == 1
    out = capsys.readouterr()
    assert out.out == "aelix 0.1.0 -> 9.9.9\n" and words in out.err


@posix_only
def test_update_installs_the_release_and_checks_the_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _version(monkeypatch)
    state = _launcher(tmp_path, monkeypatch, "0.1.0")
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: InstallMethod.INSTALL_SH)
    _stub_installer(monkeypatch, f'printf "%s" "${{AELIX_VERSION#v}}" > "{state}"\n')
    assert su.run_cli(["--update"], fetch=_feed) == 0
    out = capsys.readouterr().out
    # R13 (F7): what runs, not the copy-paste line (the first implementation: "running: curl -fsSL …").
    assert out.startswith(f"aelix 0.1.0 -> 9.9.9\nrunning: AELIX_VERSION={TAG} sh ")
    assert f"/install.sh (install.sh downloaded from {uc._INSTALL_SH_URL})\n" in out
    assert "aelix 9.9.9 is installed" in out


@posix_only
def test_a_failed_installer_passes_its_status_through_and_says_what_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R13 (X13): the docstring said 1; the installer's own status passes through,
    and what ``aelix --version`` reports is read, not assumed."""

    _version(monkeypatch)
    _launcher(tmp_path, monkeypatch, "0.1.0")
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: InstallMethod.INSTALL_SH)
    _stub_installer(monkeypatch, "exit 3\n")
    assert su.run_cli(["--update"], fetch=_feed) == 3
    assert "aelix --update: the update exited 3; `aelix --version` reports 0.1.0." in capsys.readouterr().err


class _CtrlCAlreadySeen(su._CtrlCNoted):
    """A Ctrl+C that landed between the download and the spawn."""

    def __enter__(self) -> _CtrlCAlreadySeen:
        super().__enter__()
        self.seen = True
        return self


@posix_only
def test_a_ctrl_c_noted_before_the_spawn_starts_no_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1 (X2): the check right before ``Popen``; in the first implementation nothing checked."""

    ran = tmp_path / "ran"
    _stub_installer(monkeypatch, f': > "{ran}"\n')
    monkeypatch.setattr(su, "_CtrlCNoted", _CtrlCAlreadySeen)
    outcome = su.run_plan_foreground(su.plan_update(InstallMethod.INSTALL_SH, RELEASE))
    assert outcome[:3] == (130, "interrupted before the update started", True)
    assert not ran.exists()


@posix_only
def test_an_in_place_update_a_ctrl_c_stopped_does_not_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _tty(monkeypatch)
    monkeypatch.setattr(su, "_CtrlCNoted", _CtrlCAlreadySeen)
    plan = su.UpdatePlan(InstallMethod.PIP, RELEASE, argv=(sys.executable, "-c", "pass"), display="pip install -U aelix")
    calls: list[Any] = []
    assert su.restart(su.RestartRequest("/bin/aelix", (), plan=plan), platform="linux", execve=calls.append) == 130
    assert calls == []
    assert "the update was interrupted (Ctrl+C) and exited 130; not restarted." in capsys.readouterr().err


def test_the_cli_says_when_windows_starts_the_pending_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R13 (X13): on Windows with the switch pending (ADR-0322 D3) exit 0 means
    `aelix` starts the new version once every aelix of the old one has ended."""

    _version(monkeypatch)
    # The install this platform can update from inside aelix: an install.sh plan is
    # refused on Windows (CI: exit 1 on all four windows-latest jobs).
    method = InstallMethod.INSTALL_PS1 if sys.platform == "win32" else InstallMethod.INSTALL_SH
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: method)
    monkeypatch.setattr(su, "run_plan_foreground", lambda plan: su.Outcome(0, None))
    monkeypatch.setattr(su, "launcher_for", lambda version, **_k: "C:\\v\\9.9.9\\aelix.exe")
    monkeypatch.setattr(su, "is_pending", lambda launcher, **_k: True)
    assert su.run_cli(["--update"], fetch=_feed) == 0
    assert capsys.readouterr().out.endswith(
        "aelix 9.9.9 is installed (C:\\v\\9.9.9\\aelix.exe); `aelix` starts it once every aelix 0.1.0 has ended (ADR-0322 D3).\n"
    )


def test_a_ctrl_c_while_the_feed_is_read_is_one_line_and_130(capsys: pytest.CaptureFixture[str]) -> None:
    def interrupted() -> dict[str, Any]:
        raise KeyboardInterrupt

    assert su.run_cli(["--update"], fetch=interrupted) == 130
    assert capsys.readouterr().err == "aelix --update: interrupted (Ctrl+C); nothing was installed.\n"


@posix_only
def test_an_exit_status_of_0_is_not_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """pi's ``readVersionOnPath``: a wrapper can exit 0 and install nothing."""

    _version(monkeypatch)
    _launcher(tmp_path, monkeypatch, "0.1.0")
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: InstallMethod.INSTALL_SH)
    _stub_installer(monkeypatch, "exit 0\n")
    assert su.run_cli(["--update"], fetch=_feed) == 1
    assert "reports 0.1.0, not 9.9.9" in capsys.readouterr().err


async def test_the_cli_routes_update_and_leaves_a_message_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from aelix_coding_agent.cli.args import parse_args
    from aelix_coding_agent.cli.entry import _help_version_or_update

    monkeypatch.setenv("AELIX_OFFLINE", "1")
    assert await _help_version_or_update(parse_args(["--update"]), ["--update"]) == 1
    assert await _help_version_or_update(parse_args(["--", "--update"]), ["--", "--update"]) is None
    assert await _help_version_or_update(parse_args(["hello"]), ["hello"]) is None
    assert await _help_version_or_update(parse_args(["--version"]), ["--version"]) == 0


# === the restart ===========================================================


def _tty(monkeypatch: pytest.MonkeyPatch, value: bool = True) -> None:
    monkeypatch.setattr(su, "_is_tty", lambda _fd: value)


def test_posix_execs_the_launcher_with_the_environment_aelix_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tty(monkeypatch)
    monkeypatch.delenv("SET_BY_DOTENV", raising=False)
    su.note_launch(["-c"])
    monkeypatch.setenv("SET_BY_DOTENV", "1")  # what load_dotenv adds after the snapshot
    calls: list[tuple[str, list[str], dict[str, str]]] = []
    request = su.RestartRequest(launcher="/bin/aelix", args=("--session", "s.jsonl"), cwd=str(tmp_path))
    monkeypatch.chdir(Path.cwd())
    su.restart(request, platform="linux", execve=lambda *a: calls.append(a))
    ((path, argv, env),) = calls
    assert (path, argv) == ("/bin/aelix", ["/bin/aelix", "--session", "s.jsonl"])
    assert "SET_BY_DOTENV" not in env
    assert Path.cwd() == tmp_path


def test_windows_starts_the_new_aelix_waits_and_ends_with_its_status(monkeypatch: pytest.MonkeyPatch) -> None:
    _tty(monkeypatch)
    before = signal.getsignal(signal.SIGINT)
    seen: list[list[str]] = []

    def call(argv: list[str], env: dict[str, str]) -> int:
        seen.append(argv)
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN, "a Ctrl+C would end the parent first"
        return 7

    try:
        # Python's own handler first, whatever this process inherited (a runner
        # started with ``&`` inherits SIGINT ignored, and the check below is then vacuous).
        signal.signal(signal.SIGINT, signal.default_int_handler)
        request = su.RestartRequest(launcher="C:\\a\\aelix.exe", args=("--session", "s.jsonl"))
        assert su.restart(request, platform="win32", call=call) == 7
    finally:
        signal.signal(signal.SIGINT, before)
    assert seen == [["C:\\a\\aelix.exe", "--session", "s.jsonl"]]


def test_no_terminal_no_restart(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _tty(monkeypatch, False)
    calls: list[Any] = []
    assert su.restart(su.RestartRequest("/bin/aelix", ()), platform="linux", execve=calls.append) == 0
    assert calls == [] and "no longer a terminal" in capsys.readouterr().err


@posix_only
@pytest.mark.parametrize("installs", [True, False], ids=["installed", "not-installed"])
def test_an_in_place_install_updates_in_the_terminal_then_restarts_into_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], installs: bool
) -> None:
    """R14 (X14): the launcher's version is read after the update; one that does
    not report it is said. With that check deleted Codex's run stayed green."""

    _tty(monkeypatch)
    state = _launcher(tmp_path, monkeypatch, "0.1.0")
    upgrade = tmp_path / "upgrade"
    upgrade.write_text(f'#!/bin/sh\nprintf {"9.9.9" if installs else "0.1.0"} > "{state}"\n', encoding="utf-8")
    upgrade.chmod(0o755)
    plan = su.UpdatePlan(InstallMethod.PIP, RELEASE, argv=(str(upgrade),), display="pip install -U aelix")
    calls: list[Any] = []
    su.restart(su.RestartRequest(launcher=sys.argv[0], args=(), plan=plan), platform="linux", execve=lambda *a: calls.append(a))
    assert state.read_text() == ("9.9.9" if installs else "0.1.0")
    assert [c[0] for c in calls] == [sys.argv[0]], "the session reopens either way"
    said = "the update to 9.9.9 did not install it" in capsys.readouterr().err
    assert said is not installs


def test_an_in_place_update_restarts_the_launcher_that_prints_the_new_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """F5's M52, M53: the restart starts what ``launcher_for`` found, and a failed
    update does not look for one."""

    _tty(monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(su, "launcher_for", lambda version, **_k: asked.append(version) or "/new/aelix")
    plan = su.UpdatePlan(InstallMethod.PIP, RELEASE, argv=("x",), display="pip install -U aelix")
    for status, launcher in ((0, "/new/aelix"), (2, "/old/aelix")):
        asked.clear()
        monkeypatch.setattr(su, "run_plan_foreground", lambda _plan, status=status: su.Outcome(status, None if status == 0 else "the update exited 2"))
        calls: list[Any] = []
        su.restart(su.RestartRequest("/old/aelix", (), plan=plan), platform="linux", execve=lambda *a, c=calls: c.append(a))
        assert [c[0] for c in calls] == [launcher]
        assert asked == (["9.9.9"] if status == 0 else [])
    assert "the update to 9.9.9 did not install it (the update exited 2)" in capsys.readouterr().err


@posix_only
def test_no_terminal_runs_no_in_place_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R6 (X7): in the first implementation the update ran first and the terminal was checked
    after, so a redirected stdout closed the session, updated and never reopened."""

    _tty(monkeypatch, False)
    ran = tmp_path / "ran"
    upgrade = tmp_path / "upgrade"
    upgrade.write_text(f'#!/bin/sh\n: > "{ran}"\n', encoding="utf-8")
    upgrade.chmod(0o755)
    plan = su.UpdatePlan(InstallMethod.UV_TOOL, RELEASE, argv=(str(upgrade),), display="uv tool upgrade aelix")
    calls: list[Any] = []
    assert su.restart(su.RestartRequest("/bin/aelix", (), plan=plan), platform="linux", execve=calls.append) == 0
    assert not ran.exists() and calls == []
    assert "not updated, because this is no longer a terminal aelix can reopen in; run: uv tool upgrade aelix" in capsys.readouterr().err


def test_the_launcher_is_asked_its_version_again_when_the_restart_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R5 (X6): a launcher switched back while the restart dialog was open is not
    started. The first implementation's request had no version to check (TypeError here)."""

    _tty(monkeypatch)
    monkeypatch.setattr(su, "installed_version", lambda launcher, **_: "0.1.0")
    monkeypatch.setattr(su, "find_launcher", lambda *_a, **_k: "/bin/aelix")
    calls: list[Any] = []
    request = su.RestartRequest("/bin/aelix", ("--session", "s.jsonl"), version="9.9.9")
    assert su.restart(request, platform="linux", execve=lambda *a: calls.append(a)) == 0
    assert calls == []
    assert "not restarted: /bin/aelix reports 0.1.0 now, not 9.9.9; run: aelix --session s.jsonl" in capsys.readouterr().err
    monkeypatch.setattr(su, "installed_version", lambda launcher, **_: "9.9.9")
    su.restart(request, platform="linux", execve=lambda *a: calls.append(a))
    assert [c[1] for c in calls] == [["/bin/aelix", "--session", "s.jsonl"]]


def test_after_run_restarts_only_after_a_clean_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[Any] = []
    monkeypatch.setattr(su, "restart", lambda request: ran.append(request) or 5)
    su.request_restart(su.RestartRequest("/bin/aelix", ()))
    assert su.after_run(1) == 1 and ran == []
    assert su.take_restart() is None, "a failed run's request is dropped, not kept"
    su.request_restart(su.RestartRequest("/bin/aelix", ()))
    assert su.after_run(0) == 5 and len(ran) == 1


def test_a_signal_drops_the_restart_and_refuses_a_later_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2 (F2, X4): in the first implementation a SIGTERM after "Restart now" exited the TUI with
    0 and ``after_run`` started the new aelix (live T8)."""

    ran: list[Any] = []
    monkeypatch.setattr(su, "restart", lambda request: ran.append(request) or 5)
    assert su.request_restart(su.RestartRequest("/bin/aelix", ()))
    su.note_signal_exit()
    assert su.pending_restart() is None
    assert su.request_restart(su.RestartRequest("/bin/aelix", ())) is False
    su.settle_restart(session_file=None, cwd=None)
    assert su.after_run(0) == 0 and ran == []


def test_an_unsettled_restart_never_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session the TUI ended on is read after its input loop (R4); a request the
    TUI never filled in (its loop raised) is dropped."""

    ran: list[Any] = []
    monkeypatch.setattr(su, "restart", lambda request: ran.append(request) or 5)
    su.request_restart(su.RestartRequest("/bin/aelix"))
    assert su.after_run(0) == 0 and ran == []
    su.note_launch(["--approve", "-c"])
    su.request_restart(su.RestartRequest("/bin/aelix"))
    su.settle_restart(session_file="/s/b.jsonl", cwd="/w", model=("p", "m"), thinking="low")
    assert su.after_run(0) == 5
    (request,) = ran
    assert request.args == ("--approve", "--provider", "p", "--model", "m", "--thinking", "low", "--session", "/s/b.jsonl")
    assert request.cwd == "/w"


def test_after_run_says_an_update_still_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    su.note_in_flight("9.9.9", tmp_path / "update.log")
    assert su.after_run(0) == 0
    assert f"the update to 9.9.9 is still running; its log: {tmp_path / 'update.log'}" in capsys.readouterr().err


def test_main_sync_acts_on_the_restart_after_the_run_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    import aelix_coding_agent.cli.entry as entry

    order: list[str] = []

    def run_cli(argv: list[str], ended: Any) -> tuple[int, list[bytes]]:
        order.append("run")
        su.request_restart(su.RestartRequest("/bin/aelix", ("--session", "s")))
        return (0, [])

    monkeypatch.setattr(entry, "_run_cli", run_cli)
    monkeypatch.setattr(entry, "load_dotenv", lambda: order.append("dotenv"))
    monkeypatch.setattr(entry, "register_providers", lambda: None)
    monkeypatch.setattr(su, "restart", lambda request: order.append(f"restart {request.args}") or 9)
    monkeypatch.setattr(sys, "argv", ["aelix", "-c"])
    with pytest.raises(SystemExit) as ended:
        entry.main_sync()
    assert ended.value.code == 9
    assert order == ["dotenv", "run", "restart ('--session', 's')"]
    assert su.launch_argv() == ["-c"]


def test_launcher_for_starts_the_pending_version_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """R14 (F5 M31, X14): the pending candidate inside ``launcher_for``, not only
    ``pending_launcher``; removing it left the first implementation's tests green."""

    monkeypatch.setattr(su, "find_launcher", lambda *_a, **_k: "C:\\bin\\aelix.exe")
    monkeypatch.setattr(su, "pending_launcher", lambda *_a: "C:\\v\\9.9.9\\aelix.exe")
    versions = {"C:\\bin\\aelix.exe": "0.1.0", "C:\\v\\9.9.9\\aelix.exe": "9.9.9"}
    monkeypatch.setattr(su, "installed_version", lambda launcher, **_: versions[launcher])
    assert su.launcher_for("9.9.9", platform="win32") == "C:\\v\\9.9.9\\aelix.exe"
    assert su.is_pending("C:\\v\\9.9.9\\aelix.exe", platform="win32")
    assert su.launcher_for("9.9.9", platform="linux") is None, "no pending version outside Windows"


def test_the_windows_pending_version_is_found(tmp_path: Path) -> None:
    root = tmp_path / "aelix" / "versions"
    exe = root / "9.9.9.1" / "aelix" / "Scripts" / "aelix.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    (root / ".pending").write_text("9.9.9.1\n", encoding="utf-8")
    assert su.pending_launcher(str(tmp_path)) == str(exe)
    (root / ".pending").unlink()
    assert su.pending_launcher(str(tmp_path)) is None


def test_the_launcher_is_the_aelix_this_process_started_as(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    exe = tmp_path / "aelix"
    exe.write_text("", encoding="utf-8")
    assert su.find_launcher(str(exe), platform="linux", which=lambda _n: None) == str(exe)
    main = tmp_path / "__main__.py"
    main.write_text("", encoding="utf-8")
    assert su.find_launcher(str(main), platform="linux", which=lambda _n: "/usr/bin/aelix") == os.path.abspath("/usr/bin/aelix")


def test_an_argv0_that_is_not_a_file_is_not_the_launcher(tmp_path: Path) -> None:
    gone = str(tmp_path / "aelix")
    assert su.find_launcher(gone, platform="linux", which=lambda _n: "/usr/bin/aelix") == os.path.abspath("/usr/bin/aelix")


def test_a_version_s_own_entry_point_gives_way_to_the_shared_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5 (X6): started as ``<versions>/0.1.0/aelix/bin/aelix`` (ADR-0322), which an
    update never switches; the first implementation kept that one and the update looked failed."""

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    own = tmp_path / "data" / "aelix" / "versions" / "0.1.0" / "aelix" / "bin" / "aelix"
    own.parent.mkdir(parents=True)
    own.write_text("", encoding="utf-8")
    shared = str(tmp_path / "bin" / "aelix")
    assert su.find_launcher(str(own), platform="linux", which=lambda _n: shared) == shared


@posix_only
def test_the_installer_gets_the_environment_aelix_started_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not a key the cwd ``.env`` added after the launch (``load_dotenv`` runs after ``note_launch``),
    the feed's pin over an ``AELIX_VERSION`` exported at launch (F5 M21), and no
    ``AELIX_REPO`` (R11, X11: in the first implementation it reached the installer and sent the
    pinned tag to another repository)."""

    monkeypatch.delenv("FROM_DOTENV", raising=False)
    monkeypatch.setenv("AELIX_VERSION", "v0.0.1")
    monkeypatch.setenv("AELIX_REPO", "someone/fork")
    su.note_launch([])
    monkeypatch.setenv("FROM_DOTENV", "leaked")
    seen = tmp_path / "seen"
    _stub_installer(
        monkeypatch, f'printf "%s|%s|%s" "${{FROM_DOTENV-}}" "$AELIX_VERSION" "${{AELIX_REPO-unset}}" > "{seen}"\n'
    )
    assert su.run_plan_foreground(su.plan_update(InstallMethod.INSTALL_SH, RELEASE))[0] == 0
    assert seen.read_text() == f"|{TAG}|unset"


def test_the_windows_installer_is_spawned_with_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    """R14 (X14): ``env=`` at the spawn, on the Windows plan, in the foreground and
    in the background; dropping it left the first implementation's plan test green."""

    su.note_launch([], env={"PATH": "/bin", "AELIX_REPO": "x/y"})
    _stub_installer(monkeypatch, "exit 0\n")
    spawned: list[tuple[list[str], dict[str, Any]]] = []

    class _Done:
        returncode = 0

        def wait(self) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def popen(argv: list[str], **kwargs: Any) -> _Done:
        spawned.append((argv, kwargs))
        return _Done()

    monkeypatch.setattr(su.subprocess, "Popen", popen)
    plan = su.plan_update(InstallMethod.INSTALL_PS1, RELEASE, platform="win32")
    assert su.run_plan_foreground(plan).status == 0
    asyncio.run(su.run_plan_background(plan, Path(os.environ["AELIX_CODING_AGENT_DIR"]) / "update.log", poll=0.01))
    assert len(spawned) == 2
    for argv, kwargs in spawned:
        assert argv[0] == "powershell" and "Invoke-Expression" in argv[-1]
        assert kwargs["env"] == {"PATH": "/bin", "AELIX_VERSION": TAG}
    assert "Remove-Item" in spawned[1][0][-1], "the background run removes its own download"


def test_a_quit_during_the_background_download_runs_nothing_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R16 (Codex X2's background twin): the download finishes in its thread after
    the quit, while the event loop still runs; nothing runs, and it is removed. In
    the first implementation it stayed. Once ``asyncio.run``'s own teardown has
    cancelled the download's task it stays (ADR-0323, known limits)."""

    import threading

    # F15: the download goes under tmp_path, never the real $TMPDIR.
    monkeypatch.setattr(su.tempfile, "tempdir", str(tmp_path))
    release = threading.Event()
    made: list[Path] = []

    def fetch(_url: str, dest: Path, **_kw: Any) -> Path:
        made.append(dest.parent)
        release.wait(30)
        dest.write_text("exit 0\n", encoding="utf-8")
        return dest

    monkeypatch.setattr(su, "fetch_installer", fetch)
    spawned: list[Any] = []
    monkeypatch.setattr(su.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    plan = su.plan_update(InstallMethod.INSTALL_SH, RELEASE, platform="linux")

    async def quit_during_the_download() -> None:
        task = asyncio.ensure_future(su.run_plan_background(plan, tmp_path / "update.log", poll=0.02))
        while not made:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        deadline = time.monotonic() + 30
        while made[0].exists():
            assert time.monotonic() < deadline, "the download stayed"
            await asyncio.sleep(0.02)

    asyncio.run(quit_during_the_download())
    assert spawned == [] and not (tmp_path / "update.log").exists()
    assert made[0].parent == tmp_path


@posix_only
def test_a_background_update_outlives_a_quit_in_its_own_session_and_removes_its_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R16 (F9) and F5's M24, M25: the update runs in a session of its own, a quit
    (the task cancelled) notes it for ``after_run``, and once the installer ends
    its download is gone. In the first implementation ``$TMPDIR/aelix-update-*/install.sh`` stayed."""

    gate, sid = tmp_path / "gate", tmp_path / "sid"
    made: list[str] = []
    real_mkdtemp = su.tempfile.mkdtemp
    monkeypatch.setattr(su.tempfile, "mkdtemp", lambda **kw: made.append(real_mkdtemp(dir=tmp_path, **kw)) or made[-1])
    monkeypatch.setenv("PYEXE", sys.executable)
    # F15: the stub stops polling after 600 looks (at least 30 s) and exits 9, and
    # the gate is written however the test ends, so a failing run never leaves the
    # stub running (mutant M25 left it polling forever).
    _stub_installer(
        monkeypatch,
        f'"$PYEXE" -c "import os; print(os.getsid(0))" > "{sid}"\n'
        f'n=0\nwhile [ ! -e "{gate}" ]; do\n'
        '  n=$((n + 1)); [ "$n" -gt 600 ] && exit 9\n'
        "  sleep 0.05\ndone\nexit 4\n",
    )
    try:
        _outlives_a_quit(tmp_path, gate, sid, made)
    finally:
        gate.touch()


def _outlives_a_quit(tmp_path: Path, gate: Path, sid: Path, made: list[str]) -> None:
    log = tmp_path / "agent-log" / "update.log"
    plan = su.plan_update(InstallMethod.INSTALL_SH, RELEASE)

    async def quit_while_it_runs() -> None:
        task = asyncio.ensure_future(su.run_plan_background(plan, log, poll=0.02))
        deadline = time.monotonic() + 30
        while not sid.exists() or not sid.read_text().strip():
            assert time.monotonic() < deadline, "the installer never started"
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(quit_while_it_runs())
    assert int(sid.read_text()) != os.getsid(0), "the update shares this aelix's session"
    assert su._state["in_flight"] == ("9.9.9", str(log))
    (tmp_path_download,) = made
    assert Path(tmp_path_download, "install.sh").exists(), "removed while the installer runs"
    gate.write_text("", encoding="utf-8")
    deadline = time.monotonic() + 30
    while Path(tmp_path_download).exists():
        assert time.monotonic() < deadline, "the download stayed after the installer ended"
        time.sleep(0.05)
    assert log.read_text(encoding="utf-8").startswith(f"aelix update to 9.9.9: AELIX_VERSION={TAG} sh ")


@posix_only
def test_a_launcher_that_fails_reports_no_version(tmp_path: Path) -> None:
    exe = tmp_path / "aelix"
    exe.write_text("#!/bin/sh\necho 9.9.9\nexit 1\n", encoding="utf-8")
    exe.chmod(0o755)
    assert su.installed_version(str(exe)) is None
    exe.write_text("#!/bin/sh\necho 9.9.9\n", encoding="utf-8")
    assert su.installed_version(str(exe)) == "9.9.9"


def test_a_pending_name_without_its_aelix_exe_is_not_started(tmp_path: Path) -> None:
    root = tmp_path / "aelix" / "versions"
    (root / "9.9.9.2" / "aelix").mkdir(parents=True)
    (root / ".pending").write_text("9.9.9.2", encoding="utf-8")
    assert su.pending_launcher(str(tmp_path)) is None
    (root / ".pending").write_text("", encoding="utf-8")
    assert su.pending_launcher(str(tmp_path)) is None
