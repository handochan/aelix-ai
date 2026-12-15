# Getting Started

Status: Accepted

This guide gets you from zero to a running `aelix` agent. For provider keys see
[credentials.md](credentials.md); for model selection see
[providers-and-models.md](providers-and-models.md); for custom models see
[models-json.md](models-json.md); for writing your own tools see
[extension-authoring.md](extension-authoring.md).

## Install

Aelix installs as a single global `aelix` command. The recommended path is the
checksum-verified installer, which takes it from GitHub Releases:

```bash
curl -fsSL https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh | sh
```

That script bootstraps [uv](https://docs.astral.sh/uv/) if you do not have it,
downloads the release wheels, verifies each one against the release's
`SHA256SUMS` manifest (any mismatch aborts), and installs `aelix` pinned to the
exact version the manifest named. Third-party dependencies resolve from PyPI as
usual.

If `aelix` is not on your `PATH` afterwards, the installer runs
`uv tool update-shell` for you — that appends uv's tool bin to your shell's rc
file, idempotently. It cannot fix the shell it is running in, so open a new
terminal.

The installer's last lines run the launcher it installed, in uv's tool bin
(`uv tool dir --bin`), and print its version. If another `aelix` comes first on
your `PATH` (an activated virtual environment's, or one pip or pipx installed),
typing `aelix` in that shell starts that one. The installer names it and does not
end with `done`; for an activated virtual environment it says to run `deactivate`,
and otherwise to remove the other one or put uv's tool bin ahead of it (#937).

Three environment variables configure it:

- `AELIX_VERSION` — pin an exact release tag, copied from the
  [Releases page](https://github.com/handochan/aelix-ai/releases). Without it
  the installer resolves the newest release from the GitHub API, a pre-release
  included.
- `AELIX_EXTRAS` — which extras to install. Default `tui`.
- `AELIX_PYTHON` — the interpreter uv builds the tool environment on, as a uv
  Python request. By default it is the range the release being installed runs
  on (#278): `>=3.11,<3.15` for `v0.1.0` and later, `>=3.11,<3.14` for
  `v0.1.0-beta.2` and earlier. Those older releases pin `openai<2.0`, which on
  Python 3.14 raises `'typing.Union' object has no attribute
  '__discriminator__'` in the middle of a turn (#262, #263), and `AELIX_VERSION`
  can still install them, so the installer reads the version out of the
  verified `SHA256SUMS` before it chooses. The newer range is also the range CI
  runs: the full suite runs on 3.11, 3.12, 3.13 and 3.14, on Ubuntu and on
  Windows, so on Linux and Windows whichever of them uv picks for you has been
  tested. The test suite has no macOS leg; the installer does — CI runs this
  script on macOS and checks the environment lands inside the range with
  Homebrew's Python 3.14 on the box (see *What CI measures* below).
  `uv tool install` reads neither `.python-version` nor `uv.lock`; left to
  itself it takes the newest interpreter on the machine. Override it if you
  need a specific one, e.g. `AELIX_PYTHON=3.12`.

  Unlike `AELIX_EXTRAS`, **an empty value is not "no constraint"** — it falls
  back to the default. `uv tool install --python ""` does not fail; uv ignores
  the empty request and goes back to the newest interpreter, so an empty
  `AELIX_PYTHON` would silently undo the thing the knob is for. To genuinely
  widen the range, say what you mean: `AELIX_PYTHON='>=3.11'`.

  **The knob only covers this script.** `uv tool install aelix@latest` — which
  `uv tool upgrade aelix` suggests by itself — rebuilds the environment on the
  newest Python on the machine. With `v0.1.0-beta.2` that lands on 3.14 and the
  crash above; measured, it overwrites an environment this installer had
  correctly built on 3.13. From `v0.1.0`, 3.14 is supported and that
  command no longer breaks aelix, but re-running the install line is still the
  way to upgrade: it is the one that checks the wheels.

Pass them **through the pipe**, not in front of `curl`. A `VAR=x curl … | sh`
prefix sets the variable for `curl` only; the `sh` on the other side of the pipe
never sees it and the installer silently falls back to its default:

```bash
AELIX_VERSION=vX.Y.Z AELIX_EXTRAS=tui \
  sh -c "$(curl -fsSL https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh)"
```

`UV_VERSION` picks the uv the installer installs when none is on your `PATH`, with
Astral's installer for that version (`https://astral.sh/uv/<version>/install.sh`); a
uv already on `PATH` is used as it is. From uv 0.5.6 on, the installer hands uv the
release's own wheels as constraints, which is what lets a uv before 0.12 install a
pre-release of aelix (ADR-0324); with an older uv it says so, and `uv self update`
gives a newer one.

**In a script, check the download too.** When `curl` fails before it sends a byte,
`sh` reads an empty script and exits 0, and so does `sh -c "$(curl …)"` (a failed
download piped into macOS `sh`, bash and dash exits 0 in each). Download the
installer first and run the file:

```bash
curl -fsSL -o install.sh https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh && sh install.sh
```

or use `set -o pipefail` where your shell has it (bash, zsh): the pipe then exits
with `curl`'s status.

**What CI measures.** The `install.sh e2e (ubuntu-latest)` and
`install.sh e2e (macos-latest)` jobs in `.github/workflows/ci.yml` run the
`curl … | sh` line at the top of this page on a runner with no uv — `sh` is
dash on the first and bash's POSIX mode on the second — then run it again with
uv present (the re-run that upgrades). Three more passes use the
`sh -c "$(curl …)"` form just above: with `AELIX_EXTRAS=`, with `AELIX_PYTHON=`
empty and with `AELIX_PYTHON=3.11`. Python 3.14 is put on the box before
the third pass, so the last three run with it present (on macOS, Homebrew's
3.14 is already on `PATH` for all five). A sixth pass pins
`AELIX_VERSION=v0.1.0-beta.2` with 3.14 present, and must still land below 3.14
(#278); on ubuntu a ninth goes back to it from `v0.1.0` with uv 0.11.19 first on
`PATH`, which before #932 stopped with `pre-releases weren't enabled` (ADR-0324).
After every pass a separate step
(`.github/scripts/assert-install-sh.sh`) checks what the script promises: the
`aelix` launcher is in uv's tool bin and is the `aelix` on `PATH`,
`aelix --version` is the version the verified `SHA256SUMS` named, the
interpreter and extras are the ones asked for — by default, the range the
installed release is owed — the launcher points into a version directory with
uv's tool path a symlink to it (#934), and the download directory was removed.
Two more passes run the line while an aelix session is open (the upgrade above),
and another runs it twice: with uv's tool bin first on `PATH`, where the launcher's
version line must be followed by `done`, and with an activated virtual
environment's own `aelix` ahead of it, where it must be followed by the line that
names that one, `deactivate` must be said, and `done` must not appear (#937). Each pass is one of those two forms with only the URL changed, to the
**checked-out** script; the fetch from raw.githubusercontent.com is not part of that
measurement, and neither is the `uv tool update-shell` branch — on these
runners `aelix` is already on the script's own `PATH` when it finishes.

Extras:

- `tui` — the interactive terminal UI (prompt-toolkit + Rich). Needed for the
  default interactive mode; the bare install (`AELIX_EXTRAS=`) still supports
  `--print`, `--mode json`, and `--mode rpc`.

`tui` is the only extra.

> **[PyPI publishes `0.1.3`](https://pypi.org/project/aelix/0.1.3/#files), a final release.**
> Every release tag publishes its version to all four names (ADR-0240 removed the
> gate that kept pre-release tags off PyPI, from `v0.1.0-beta.2` on), and pip and
> uv prefer a final release to a pre-release, so `pip install aelix`,
> `pipx install aelix` and `uv tool install aelix` resolve `0.1.3` with no
> pre-release flag. The installer above stays the recommended path: it is the only
> one that checks the wheels against the release's `SHA256SUMS`.
>
> **Before `0.1.0b2` those commands were a trap.** Each of the four PyPI names
> carried one reservation release, a metadata-only `0.0.0a0` (pypi.org on
> 2026-09-09 listed nothing else for `aelix`), and pip and uv, which take the
> newest candidate when *every* candidate is a pre-release, resolved it.
> uv's own suggested upgrade, `uv tool install aelix@latest`, then found no entry
> points and removed the working `aelix` you were trying to upgrade
> (`update_check.py`).

### Upgrading and uninstalling

`aelix --update` does it for you (#124,
[ADR-0323](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0323-aelix-update-and-the-launch-dialog-run-the-install-command-and-restart.md)):
it reads the release feed at once, says so and exits 0 when you are up to date, and
otherwise prints `aelix <yours> -> <new>` and runs the update for the way aelix was
installed: this install line, pinned to the new release's tag (`AELIX_VERSION`),
`uv tool upgrade aelix`, `pipx upgrade aelix` or `pip install -U aelix`. It counts
the update only when `aelix --version` then prints the new version (otherwise it
exits 1 and says what it printed); when the installer fails, it exits with the
installer's status. A feed entry whose tag is not `v` + its version is not a release
it runs, and a feed with none it can run is a feed it could not read (exit 1). A
source checkout and an install aelix cannot identify run nothing. On Windows it runs
only for an `install.ps1` install; close every aelix and run the command it names
for the others. With an install made before #934 the new version then waits until
every open aelix of the old one has ended, and it says so. Ctrl+C stops it with one
line and exit 130: before the installer starts, nothing runs; once it runs, the
installer gets the Ctrl+C too and aelix waits for it to end. It takes no other
option but `--offline`, which makes it read nothing and exit 1. Measured live on
macOS in a scratch `HOME`: from `0.1.0` installed by this line, it ran this line
pinned to `v0.1.1` and `aelix --version` went from `0.1.0` to `0.1.1`.

When the launch check finds a newer release and this install's update can run here,
the TUI asks once it has started (after the first-run setup, and behind any dialog
that is open): **Update now**, **Not now** or **Skip this version**. For its first
half second on screen, Enter, a digit or a row's letter does not answer it, so what
you were typing does not choose for you; the arrow keys move at once, and Esc or
Ctrl+C answers *Not now* at once. *Not now*, and *Update now* too, put it off for
that version for a day (until then the launch notice names `aelix --update`); *Skip
this version* never asks about that version again, and a newer one asks. *Update
now* runs this install line in the background while you go on working, with a
status line and its output in `~/.aelix/agent/update.log`; when it worked, a
second dialog says the new version takes effect after a restart and offers
**Restart now**, which waits until no answer is running (one an extension started
too), then closes aelix and opens the session it was on in the new version, with
the model, provider and thinking level it had then (when you started aelix with
`--api-key`, only the `--model`, `--provider` and `--thinking` you typed) and the
other options you started it with. With text in the editor it does not close, and keeps the text; the
new version starts the next time you start aelix. A SIGTERM or a closed terminal
after **Restart now** ends aelix without restarting it. A `uv tool`, `pipx` or `pip`
install replaces the files the session runs from, so for those *Update now* asks
once more, **Update and restart** or **Not now**, and only then closes the session,
updates in the terminal and opens it again; it closes nothing when its input or
output is not a terminal, and names the command to run instead. The update needs
`uv` (or `pipx`) on `PATH` for those installs; without it the launch notice names
the command. `checkForUpdates: false` and `--offline` turn the check, the notice
and the dialog off; `-p`, `--mode json` and `--mode rpc` never check or ask.

Re-run the same `curl … | sh` line to upgrade: it resolves the newest release and
re-runs the whole checksum-verified install. **It works while aelix runs** (#934,
[ADR-0322](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0322-the-install-line-installs-beside-the-running-aelix-and-switches.md)):
each release is installed in a directory of its own,
`${XDG_DATA_HOME:-~/.local/share}/aelix/versions/<version>`, and only once that
copy's own `aelix --version` prints the release's version does the `aelix`
launcher in uv's tool bin switch to it (a symlink straight to that version). A
session that is open keeps running the version it started with until you restart
it, and the installer says how many are open. An old version is deleted, by that
install or a later one, once nothing runs from it (on macOS that includes a session
on a framework-build Python, which names its version only in its environment:
Homebrew's measured in CI, Apple's Command Line Tools' locally, python.org's read
from CPython's source), and never before the new one is switched to. An install made before #934 is
moved the same way; while one of its sessions is open its directory stays where it
is and the next install moves it. One install runs at a time (a second one stops
and names the first one's pid). If any step fails, the installed version is left
as it was and the last line says so.

Measured in CI's `install.sh e2e` jobs on ubuntu and macOS (probe run
[46445947643](https://github.com/handochan/aelix-ai/actions/runs/46445947643) and,
on the installers after review round 2,
[46515923138](https://github.com/handochan/aelix-ai/actions/runs/46515923138)): from
an install of `v0.1.0` made by the line before #934, with an aelix session open,
the line exits 0, `aelix --version` prints the new release, and the open session
still answers; a second install switches under a session of the new layout, which
keeps running from its own version; after it closes, the next install deletes that
version; and an install that fails keeps the installed version and nothing of its
own. In run 46515923138 (and 46483062132 before it) the macOS job also holds a
session on Homebrew's Python 3.14 through an install: its version stays while it
runs, and the install after it closes deletes it.

The extensions you installed with `aelix extension install` stay (#926,
[ADR-0321](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0321-an-aelix-reinstall-keeps-the-installed-extensions.md)).
`uv tool install --force` rebuilds aelix's environment from uv's receipt, which
does not list them, so until this fix a re-run deleted every one of them. The
installer now reads them from the current environment first (a git install at its
commit, a directory or file that is still there, a package at its version) and
installs them with the new release, which also writes them into the receipt (a
plain `uv tool upgrade aelix` over an install-line install still exits 1 and
changes nothing, because that receipt names the installer's deleted
`--find-links` directory: measured on this layout with uv 0.11.19 and 0.13.12, with
and without `--reinstall`, #464; re-run the line instead. Do not make that
directory again: with it there, uv 0.11.19's upgrade changed the running version's
environment in place and removed an extension from it, ADR-0322). It prints each one it
carries, with the extras uv's receipt asked for it with, then the new aelix's
`aelix extension verify` verdict. One whose files, entry points or dependencies
(`Requires-Dist`, `Provides-Extra`) come out different from before is taken out
again. When the reinstall fails with them (one that does not install with the new
release, or an index install from an index the installer's uv does not see), aelix
is installed alone and they are added back one at a time, so only that one is left
out. Each one left out is named. One taken out, or whose directory or file is gone,
or that came from a checkout that is not git, is named with the command that
reinstalls it or with why there is none; an index install's command takes
`--index-url` for an index you named that way, and a command keeps the extras uv's
receipt asked for. One that uv could not install with the new release is named on a
line of its own after uv's message, as `uv could not install it with aelix
<version>`, with a command only for an index install, since the same git commit,
directory or file fails the same way again. One left out that is in the new
environment anyway, because something installed requires it (the release, another
extension, a requirement of uv's receipt), is named as there, with whether it is
what was installed before, and the verify runs whenever the new environment has an
extension, carried or not (#936). If the current environment's
Python no longer runs, the installer names its extensions from their files instead.
The update goes ahead either way.

`uv tool upgrade aelix` exits 1 (above). A hand-typed `uv tool install --force
aelix` keeps only what the receipt names, and it does not work in place any more:
with uv 0.13.10 it replaced uv's tool-path symlink with a new directory of its own
and pointed the launcher at that (measured on macOS); the next run of the install
line takes that for an install made before #934 and moves it back into the
versions (ADR-0322 M15). Use the install line instead. From 0.1.1, `aelix extension list` names a recorded
extension that is not installed (`aelix extension verify` and `aelix status` say
so in one line), `aelix extension restore` puts it back at its pinned commit or
file hash, and an interactive start does that by itself before extensions load
(Ctrl+C stops it and the start goes on; `-p` and `--mode json|rpc` print one line
naming the command instead; `--offline` skips it). What comes back by itself is
the last `aelix extension install` aelix recorded of each extension, and only when
it is at its pin. Not
restored: a source you only registered with `aelix extension source add`; an
install followed by a `source add` of another commit of its repository (aelix
takes the registered commit for a later install); an older
install of an extension you later installed again from another commit or file (its
line gives the command for the one aelix reads as the latest, which is wrong in a
few flows, for example after an install with `--no-verify` (ADR-0321 Known
limits): then reinstall the commit you want with `--repin`); and every
extension recorded before a
git or path record that names no extension and is not of the same repository or
distribution as one recorded (aelix 0.1.0 wrote one for a git install of an
extension a wheel had installed; a source registered later is one too), since it
could be a newer install of any of them: each is listed with `aelix extension
restore <name>`, which restores it. Details:
[ADR-0321](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0321-an-aelix-reinstall-keeps-the-installed-extensions.md)
D3.

When aelix notices a newer release at launch, it prints that line with the
release it named pinned on the `sh` side of the pipe, so what installs is what
it told you about:

```bash
curl -fsSL https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh | env AELIX_VERSION=vX.Y.Z sh
```

`env` rather than a bare `AELIX_VERSION=… sh` prefix, so the line also works
in csh and tcsh. Until [#386](https://github.com/handochan/aelix-ai/issues/386)
the notice printed `AELIX_VERSION=… curl … | sh`, the shape the knobs section
above warns about, and that line reinstalled the newest release instead.

To remove it again, delete the launcher, uv's tool path (a symlink) and the
versions (CI's `install.sh e2e` jobs run these on those symlinks before their
upgrade passes, and then find no `aelix` on `PATH`):

```bash
rm -f "$(uv tool dir --bin)/aelix"
rm -rf "$(uv tool dir)/aelix" "${XDG_DATA_HOME:-$HOME/.local/share}/aelix"
```

`uv tool uninstall aelix` is not enough any more (ADR-0322): uv 0.13.10 removes
the symlink and `versions/<version>/bin/aelix`, the entry point the version's
receipt names, beside its environment, and leaves the launcher and the environment
`versions/<version>/aelix` it leads to (seen on macOS), so `aelix` still starts
(on macOS, and on CI's ubuntu and macOS runners, run 46483062132), and uv 0.11.19
empties the version behind the symlink and leaves the launcher pointing at it
(macOS). `uv tool list` does not list aelix
either: it lists no tool whose directory is a symlink (uv 0.11.19 and 0.13.10).

If you are behind a shared IP (CI, corporate NAT), the anonymous GitHub API limit
of 60 requests/hour can make the release lookup fail. Set `GITHUB_TOKEN`, or pin
`AELIX_VERSION` — a pinned tag skips that API call entirely.

### Windows

The repository root carries an `install.ps1` that mirrors `install.sh` step for
step — same release download, same SHA256SUMS gate, same version-pinned `uv`
install ([#106](https://github.com/handochan/aelix-ai/issues/106)):

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1 | iex"
```

That line takes the newest release. Windows became usable in `v0.1.0-beta.2`;
pinned to anything older, it installs a build without the Windows fixes on this
page.

It takes the same knobs as `install.sh`, read from the environment:
`AELIX_VERSION`, `AELIX_EXTRAS`, `AELIX_REPO`, `AELIX_PYTHON`, `UV_VERSION`,
`GITHUB_TOKEN`.
Set them with `$env:` **before** the pipe — `iex` runs the script in the current
session, so it sees them (measured on PowerShell 7.6.5):

```powershell
$env:AELIX_VERSION = 'vX.Y.Z'
irm https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1 | iex
```

Until #124 the launch-time update notice of an `install.ps1` install printed a
one-line form of the same thing; it now asks and runs the line itself, or names
`aelix --update` (ADR-0323). To run that form yourself: like the install line
above, it runs from `cmd.exe` and from PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "Set-Item env:AELIX_VERSION 'vX.Y.Z'; irm https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1 | iex"
```

It has no `$` on purpose. Typed into PowerShell, a `$env:AELIX_VERSION='…'`
inside that double-quoted string is expanded by your session before the inner
one runs, and the install comes out unpinned: asked for `v0.1.0-beta.1`, it
installed `0.1.0b2` (#386; measured with pwsh 7.6.5 as both the outer and the
inner shell, and on CI's Windows legs). The pin lives only in the inner
`powershell` process, so your session is left as it was.

One knob differs from POSIX: `AELIX_EXTRAS=` cannot select the bare CLI here.
Assigning `''` to a Windows environment variable deletes it, so an empty value is
indistinguishable from unset and falls back to `tui`. For the bare CLI, run
`uv tool install --force --find-links <dir> aelix` yourself, with aelix closed. Over
an install-line install a hand-typed `uv tool install --force` (measured as
`uv tool install --force --with pip aelix`, uv 0.13.10, on CI's windows-latest)
replaces the junction with a directory of its own; with an aelix session open it
stops with `Failed to install entrypoint` (the running `aelix.exe`) and leaves a
directory `uv tool list` calls malformed, although `aelix` still starts. The next run
of the install line moves either back into the versions (ADR-0322 M15).

**Upgrading while aelix runs** (#934,
[ADR-0322](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0322-the-install-line-installs-beside-the-running-aelix-and-switches.md)).
Re-run the install line; open aelix windows can stay open. Each release goes to
`%LOCALAPPDATA%\aelix\versions\<version>`. The `aelix.exe` launcher is never
rewritten once it exists (a running one cannot be replaced); it starts
`<uv tool dir>\aelix\Scripts\python.exe`, and that path is a junction the
installer points at the new version once its own `aelix --version` prints the
release's version. An open session keeps running its version until you restart it.
The first upgrade from an install made before #934 is the exception: while a
session of that install is open, the new version waits beside it, `aelix` (in a
new window too) still starts the old version, and a hidden waiter makes the switch
when the last of those sessions closes; the installer says so. If Windows restarts
first, the next run of the line makes the switch (read from the installer's code; no
restart was measured). Measured in CI's
`install.ps1 e2e` jobs under Windows PowerShell 5.1 and pwsh 7 (probe run
[46445947643](https://github.com/handochan/aelix-ai/actions/runs/46445947643) and,
on the installers after review round 2,
[46515923138](https://github.com/handochan/aelix-ai/actions/runs/46515923138)):
from an install of `v0.1.0` by the line before #934 with a session open, the line
exited 0 and the switch waited; the session kept answering; once it closed, the
waiter switched 0.28 to 2.36 s after it closed, across both shells in run
46515923138 (bounds from the jobs' timestamps, the waiter log's one-second stamps and
the moved directory's millisecond stamp). A session of the new layout kept answering
while a second install switched the junction, and its `python.exe` stayed under its
own version's directory.

To remove it: `cmd /c rmdir "%APPDATA%\uv\tools\aelix"` (the junction only; use
the directory `uv tool dir` prints if yours differs), then delete `aelix.exe` from
the directory `uv tool dir --bin` prints and the folder `%LOCALAPPDATA%\aelix`
(CI's `install.ps1 e2e` jobs do these three on the junction before their upgrade
passes: `rmdir` left the versions' 7,532 entries as they were, and afterwards no
`aelix` was found; runs 46483062132 and 46515923138). `uv tool uninstall aelix` (uv 0.13.10) removes
the junction and leaves `aelix.exe` and the version (CI, same run), so nothing is
freed, and `aelix` then stops with `uv trampoline failed to canonicalize script
path`.

**What is measured, and by whom.** CI runs the full test suite on
`windows-latest` under Python 3.11, 3.12, 3.13 and 3.14, and a red leg fails the run on every branch;
it also runs `install.ps1` end to end there, under both pwsh 7 and Windows
PowerShell 5.1 (the `install.ps1 e2e (pwsh)` / `install.ps1 e2e (powershell)`
jobs in `.github/workflows/ci.yml`). CI drives the **checked-out** script
through the same `| iex` path; the fetch from raw.githubusercontent.com and the
`-ExecutionPolicy Bypass` flag above are not part of that measurement. What that
job asserts is the launcher, `aelix --version` and the interpreter, and it
says so in its own header (`.github/scripts/assert-install-ps1.ps1`); a third
pass pins `v0.1.0-beta.2` with Python 3.14 on the runner and checks it still
lands below 3.14 (#278), and a later one runs the line with uv off `PATH` and
`UV_INSTALL_DIR` naming another directory, where install.ps1 has looked for the uv
it installed since #462. For 0.1.3, the `candidate-smoke` jobs in
[`release.yml`](https://github.com/handochan/aelix-ai/blob/main/.github/workflows/release.yml)
install the candidate wheels on Windows, macOS and Linux and require an installed
one-shot print turn against a local stub before publication.

On a real Windows host the maintainer checked the beta.2 candidate by hand on
2026-09-09: a `bash` tool call that prints Korean renders as Korean rather than
mojibake, the model correctly reports it is on PowerShell and writes PowerShell
syntax instead of `&&`, and the TUI paints (footer, `/thinking` picker, tool
cards). That is **one person, one machine, one locale**, on top of the CI leg —
which is why Windows is labelled experimental, not a claim of broad coverage. The README's
*Platform support* section is the canonical statement; `SLICE-STATUS.md` at the
repository root tracks the remaining Windows gaps.

Three of beta.2's Windows fixes have no human witness at all — CI and
source only. Nobody has watched a `pwsh.exe` planted in the working directory
lose to `PATH` ([#241](https://github.com/handochan/aelix-ai/issues/241)), the
`!command` credential cache do its caching
([#240](https://github.com/handochan/aelix-ai/issues/240)), or a shell that will
not load come back as exit 127
([#243](https://github.com/handochan/aelix-ai/issues/243)).

Two things are known to still bite. A program that opens the Windows console
**directly** — a git credential prompt, `Read-Host -AsSecureString`,
`Get-Credential` — can still put a prompt there that nothing answers, and burn a
command's whole timeout; nothing in this release changed that. And the upgrade
path itself is unexercised: the previous beta had no Windows story, so
"installed, notified, upgraded" cannot be tried until a second release exists.
WSL2 remains a fine alternative — install there exactly as you would on Linux.

## Set a provider key

`aelix` needs a provider API key. The simplest path is an environment variable:

```bash
export OPENAI_API_KEY=sk-...        # or ANTHROPIC_API_KEY / OPENROUTER_API_KEY / ...
```

See [credentials.md](credentials.md) for the full list of
providers and their environment variables, plus the `--api-key` flag and the
`models.json` `apiKey` field as alternatives.

## Run

```bash
aelix                                            # interactive agent (TUI)
aelix --model openai/gpt-4o-mini "summarise this repo"
aelix --print "what files changed?"              # one-shot, prints to stdout
aelix --help                                     # full flag reference
```

Model ids use the `<provider>/<model>` form (e.g. `openai/gpt-4o-mini`,
`anthropic/claude-sonnet-4-6`). The prefix names the provider; when you hold no
key for that provider but do hold an OpenRouter key, `openai/…`, `anthropic/…`
and the other prefixes OpenRouter also uses go to **OpenRouter**, and with keys
for both they go to the vendor. A key that came from a project's `.env` never
decides that — it only authenticates the route. Use `openrouter/<id>` or
`--provider <name>` to pick explicitly —
[providers-and-models.md](providers-and-models.md#how-a---model-string-becomes-a-provider)
has the whole rule. List what is available with:

```bash
aelix --list-models            # catalog rows available with your credentials and settings
aelix --list-models gpt        # fuzzy-filter by pattern
```

## Modes

`aelix` runs interactively by default. The other modes are for scripting and
embedding:

| Invocation            | Mode        | Output                                   |
| --------------------- | ----------- | ---------------------------------------- |
| `aelix`               | interactive | the TUI (requires the `tui` extra)       |
| `aelix --print` / `-p`| one-shot    | the assistant response on stdout         |
| `aelix --mode json`   | headless    | line-delimited JSON event stream         |
| `aelix --mode rpc`    | headless    | JSONL command/response protocol on stdio |

`--mode text` is the default output format, not a mode selector: on a TTY
`aelix` stays interactive unless you pass `--print` (or pipe input on stdin),
which is what selects one-shot output. `--print` also opportunistically eats the
next token as the message, so `aelix -p "hello"` and `aelix --print hello` are
equivalent.

### Exit codes

`-p` and `--mode json` take the exit code from the run's last user prompt and
the background notice turns after it, also when the run has only one prompt.
They exit `0` when each of those turns ends on the model's answer, and `1` when
any of them failed: a provider error that outlasted the
[automatic retries](providers-and-models.md#automatic-retry), a `/login` token
refresh that kept failing until the retries ran out, an aborted request. So a
single prompt that answered, followed by a notice turn that failed, exits `1`,
and so does a failed notice turn followed by one that answered. A failed earlier
user prompt does not count once a later one answers
(`test_print_verdict_611.py`). An answer cut off at the model's output
token limit exits `0`, and `-p` prints it. A failed answer left by an earlier run
does not count: `--continue` with no prompt, or with a prompt an extension
handles, exits `0`. `-p` writes the error to stderr. `--mode json` writes
nothing extra: the failed answer's `turn_end` event carries its `stop_reason`
and `error_message`. An [automatic compaction](compaction.md#automatic-compaction)
that fails after the answer does not change the exit code: `-p` prints the
answer and writes `Auto-compaction failed: <reason>` to stderr. A request the
provider refused as too long is a failed answer when that compaction could not
recover it - nothing to compact yet (the session's first turn), or it failed or
was cancelled: both exit `1`, and `-p` writes the provider's error to stderr
(after one `Context overflow recovery failed: <reason>` line when the compaction failed);
until this release such a run printed nothing and exited `0` (#391). Both also exit
`1`, with the reason on stderr, when aelix cannot start the run or fails during it. A run ended by a signal exits `128`
plus its number (`143` for `SIGTERM`). pi's `--mode json` exits `0` for a
failed answer; aelix's exits `1` so that a script sees it in `$?`.

## Common flags

```bash
aelix --continue                 # continue the most recent session that has a
                                 #  conversation (-c)
aelix --resume                   # pick a previous session interactively (-r)
aelix --resume <id>              # resume a specific session by id/prefix
                                 # (all three come back on the model the session
                                 #  last used, if it can still run, unless you
                                 #  pass --model, --provider or --api-key or an
                                 #  agent profile names a model)
aelix --no-session               # in-memory session, not persisted
aelix --thinking medium          # off | minimal | low | medium | high | xhigh | max
                                 # (the level is remembered per session: --continue
                                 #  and --resume come back at the level you left)
aelix --append-system-prompt "Be terse."
aelix --no-context-files         # skip auto-discovered AGENTS.md context (-nc)
aelix -xt bash                   # run without the bash tool (--exclude-tools;
                                 #  names or quoted '*' patterns, see tools.md)
aelix --export session.jsonl out.html   # render a saved session file to HTML
aelix --offline                  # skip rg/fd downloads and HTTP(S) catalog fetches (= PI_OFFLINE=1 / AELIX_OFFLINE=1)
aelix @path/to/file.py "explain this"   # inline a file into the first message
```

Run `aelix --help` for the complete, authoritative list.

Root commands use `aelix [--offline ...] <extension|docs|status|update|sessions> [arguments]`.
Only `--offline` may go before the command; other launch options cause exit 2
instead of starting an agent session. For example:

```bash
aelix --offline status --no-extensions --json
aelix --offline docs getting-started
aelix --offline extension list
aelix -p status                  # intentionally ask the agent about "status"
aelix -p -- status               # -- ends options; status is a message
```

`status` and `docs` accept the offline flag before the command, and reject it
afterward. `aelix update --models` refreshes model catalogs. With a leading
`--offline`, it reaches the update command and exits `1` with
`model catalogs not refreshed: offline`. Command help goes after the command (`aelix status --help`).
Option values and an already started prompt keep their existing meaning;
an unknown long option immediately followed by a command word is a usage error.
Use an explicit extension value (`--custom=status`) when that word is a value.
After bare `--`, flag-shaped tokens are messages and `@files` remain file inputs.

## System prompt files

Place `SYSTEM.md` or `APPEND_SYSTEM.md` in `~/.aelix/agent/` to customize every
launch, or in `<cwd>/.aelix/` for one project. `AELIX_CODING_AGENT_DIR` changes
that global directory. Project files load only after Project Trust approves
that directory; headless runs deny by default unless a saved trust decision
or `--approve` allows it.

```bash
mkdir -p ~/.aelix/agent
printf '%s\n' 'Answer in Korean. Give short progress updates during long tasks.' > ~/.aelix/agent/APPEND_SYSTEM.md
aelix
```

`APPEND_SYSTEM.md` adds instructions after the base prompt and before AGENTS.md
context. `SYSTEM.md` replaces the complete generated base, including tool
instructions and extension/documentation signposts. Use APPEND_SYSTEM.md when
you want to retain those. The startup `[Context]` row shows loaded file paths.

Base precedence is CLI prompt flags → a replace agent profile → trusted project
SYSTEM.md → global SYSTEM.md → built-in prompt. An append profile adds its
body to the selected base. Explicit append flags suppress APPEND_SYSTEM.md
discovery; otherwise the trusted project file wins over the global one, and
only one append file is used. Blank selected files mask global files and restore
the default base or add nothing. Read failures warn and continue; files must be
regular UTF-8 files no larger than 1 MiB. A UTF-8 BOM is accepted.

Files are read again on `/reload`, `/new`, `/fork`, `/resume`, `/agents use` and
other live prompt rebuilds. `--no-context-files` only skips AGENTS.md; it does
not disable SYSTEM.md or APPEND_SYSTEM.md. Use uppercase names as shown: lookup
is case-sensitive on Linux and follows the filesystem's case rules elsewhere.
For delegated child profile behavior, see [ADR-0257](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0257-system-prompt-file-discovery.md).


## Two terminals on one session

`aelix --continue` picks the same session file for every terminal you run it in
from the same directory, so opening a second tab lands on the session the first
one is already using. Only one of them can write to it: a session records where
each turn attaches, and two terminals writing at once used to leave one
terminal's turns on a branch nothing ever replayed again.

On POSIX in 0.1.3, the second terminal shows **This session is open in Aelix Studio.** or
**This session is open in the Aelix CLI.** when it can verify a cooperating
local writer. Windows uses the generic prompt under ADR-0316. The generic
prompt presents the same choices when attribution is unavailable.

```
This session is already open in another terminal.
  ~/.aelix/sessions/<project>/2026-09-20T…jsonl

→ Fork and continue here (a new session file, same history)
  Open read-only (view only; this terminal cannot write)
  Cancel
```

- **Fork and continue** copies the conversation into a new session file and
  works there. The first terminal keeps the original. The fork is now the most
  recent session in this directory, so the next `aelix --continue` here comes
  back to it.
- **Open read-only** shows the session without writing to it. You can read,
  scroll and use the read-only commands; `/fork` gives you a writable copy.
- **Cancel** exits.

When `/resume` is idle, selecting a session held by another writer shows
the same attribution when available and offers Fork or Cancel. The current
session stays open on Cancel.

`-p`, `--mode json` and `--mode rpc` cannot ask, so they stop with an error
naming `--fork <path>`, `--session <other>` and `--no-session`. A verified
stdio RPC launcher can also opt into the machine-readable refusal described
in [ADR-0316](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0316-session-writer-attribution.md).

Quitting a terminal frees its session immediately, and so does killing one —
the lock is held by the operating system, so there is nothing to clean up. You
will see an empty `<session>.jsonl.lock` file beside each session on macOS and
Linux; it is not a session and never appears in `--resume` or `--continue`.

## Inside the interactive TUI

The TUI accepts slash commands (type `/` to see completion). Highlights:

- `/model` — switch the active model.
- `/clear` — clear the transcript.
- `/compact` — summarise and compact the context.
- `/cost` — show token usage and cost so far.
- `/tool` (or `/tools`) — turn tools on and off; see [tools](tools.md).
- `/skill` (or `/skills`) — turn skills on and off. A skill runs as
  `/skill:<name>` and a prompt template as `/<name>`; the `/` menu lists both
  (typing a skill's name alone finds it too). See
  [skills-and-prompts](skills-and-prompts.md).
- `/resume` — switch to another session. A long one opens on its last 100
  messages; `/history` shows earlier ones. See [sessions](sessions.md).
- `/name <text>` (or `/rename <text>`) — set the current session name. Both
  `/resume` and `aelix --resume` show the latest saved name and can fall back to
  a prompt from the session file. Damaged records are skipped with the
  same recovery rules used when reopening the session. `/name` without arguments
  and `/session` show the saved name or a first prompt preview from the active
  branch. An unnamed branch with no displayable user text shows `(unset)`.
  Both commands show the reason if the name lookup fails (#911).
- `/session` — show session information and usage. When the main session runs
  under an [agent profile](agent-profiles.md), `/session` shows its full name
  when it fits and shortens it with an ellipsis otherwise.
  The built-in footer can shorten or omit the name as space runs out, as tested
  at 40, 60, 80 and 120 columns in both layouts. Use `/agents use <name>`
  to switch profiles and `/agents default` to go back to no agent profile;
  `/agents use` alone opens a picker of both (#912, #945).

To start a new line in the input, type `\` and press Enter. It works wherever the
cursor is, also in the middle of a line or of a draft that already has lines: the `\`
right before the cursor turns into the line break. `\\` and Enter sends the line with
one literal backslash in it, and a `\` that is not right before the cursor stays as
typed.

While the model is answering, Enter sends a line as a steer, which the model reads at
its next step (after the text it is writing, or after a tool's result), and `Alt+Enter`
queues it as a follow-up for after the answer. A queued line is shown under the answer as
`Steering: …` or `Follow-up: …` — steering lines first, the order the model takes them —
and moves into the transcript when the model takes it, so the transcript reads in the
order the model saw things. `Alt+Up` brings the queued lines back into the input, as the
`↳ Alt+Up to edit all queued messages` row under them says when there is room for it.

A line that starts with `/` is a command while the model answers too, never a message
to it. Commands that only show something or change a setting run at once: `/thinking`,
`/model` (and their pickers), `/settings`, `/skill`, `/tool`, `/permissions`, `/help`,
`/cost`, `/stats` and the like. A new model or thinking level is used from your next
message (or a retry of this one), and a dim line says so. `/quit` stops the answer and
quits. An extension's command runs at once, an extension's panel opens, and a prompt
template or `/skill:<name>` is expanded and its text steered into the answer (with
`Alt+Enter`, queued as a follow-up).

In the TUI, `/settings` → **Completed thinking** saves the display preference
as `completedThinkingDisplay`. Choose **full** (the default) to keep the
reasoning text, or **collapsed** to show a `💭 Thinking… (/expand N)` line for
each part committed to scrollback. Reasoning that resumes while the answer owns
the live window appears when that part completes. A thought that resumes this
way can show two collapsed lines around the live answer and one for the saved
block on replay. With **Thinking blocks** visible, the ordinary reasoning tail
appears as it streams before the answer. Ctrl+T toggles **Thinking blocks** for
the session. [ADR-0319](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0319-tui-completed-thinking-display.md)

Commands that would change the session under the answer — `/new`, `/resume`, `/fork`,
`/clone`, `/import`, `/reload`, `/compact`, `/clear`, `/login`, `/extension`,
`/name <text>`, `/agents use` or `run` — do not run then: the line stays in the input and
the row under it says why, so you can press Enter again once the answer is over, or `Esc`
to stop it. `Alt+Enter` on a command does the same as Enter. What a command prints while
the answer streams appears under it, once that message is done.

When a turn is over, the `Working…` row leaves one dim line behind in the
transcript, one blank row under what the turn left: `✓ done · 4.2s · 14:05` — how
long the turn took and the time it ended.
A turn you stopped reads `stopped · 2.9s · 14:05` (one stopped while it waited to
retry too), and one that failed shows the time alone under its red `✖` line. A reply
that came in under a second reads in milliseconds (`✓ done · 840ms · 14:05`).
Commands such as `/compact` leave no such line, and neither does a turn an extension
started.

Press `Esc` to interrupt a running turn (this cancels in-flight tools, including
`bash`, `grep`, `find`, `read`, `write`, `edit`, and `ls`). Press `Ctrl+G` to
edit the current input in `$VISUAL` / `$EDITOR`.

If the model had not answered yet, `Esc` also takes your message back: it leaves the
context, so the next request does not carry it, and returns to the input box as you
typed it, ahead of any lines you queued and anything you were typing. What already ran
stays: once a tool has run, its call and result and the message behind them are still in
context, and only a steer or follow-up sent after them comes back. That holds for a batch
of tools with one still running: those that finished keep their results, and the model reads
that the running one was stopped and may have partly run, with what `bash` had printed. A
large paste comes
back as its `[Pasted text #N +M lines]` placeholder, in its place among your words, and
submits byte for byte; a large queued line comes back as one placeholder. A second
`Ctrl+C` within two seconds leaves the text alone, as does `Esc` on a `!` line; after that
they clear the box as usual.
The text stays in the session file on the branch left behind, so the `/resume` list's
preview and `last:` line can still show it.

`Esc` and `Ctrl+C` also [stop a compaction](compaction.md#stopping-a-compaction), `/compact`
or an automatic one, and nothing of it is saved.

A line that starts with `!` runs in your shell instead of going to the model:

- `!cmd` runs `cmd` and prints its output; the model sees the output too, from
  its next turn on.
- `!!cmd` runs it the same way, but the model never sees the output.

As soon as you type the `!`, the input shows it is in shell mode: the `!` (or
`!!`) takes the place of `❯`, the lines above and below the input turn magenta,
and the row under the input says what Enter will do. Backspace right after the
`!` leaves shell mode with your command kept; `Esc` clears the whole input.

You can run a `!` command while the model is answering, or while a command such
as `/compact` runs. Enter runs it at once and the answer goes on. The command,
whether it is still running, and the last lines of its output are shown under
the answer, above the input; when the turn is over they move into the
transcript, with all of the output, and a `!cmd` output reaches the model on its
next turn. (Before, such a line was sent to the model as text.) One command runs
at a time: Enter on a second `!` line while one runs keeps it in the input, and
the row under the input says why. `Alt+Enter` on a `!` line while the model
answers runs it after the turn instead. `Esc` during a turn still interrupts the
turn; it does not stop a `!` command.

A long paste that starts with `!` is not a shell command, and one that starts
with `/` is not a slash command. A paste of 6 or more lines, or of 1000 or more
characters, is shown as `[Pasted text #1 +6 lines]` and is sent to the model as
text, as it is drawn — a stack trace that begins `/Users/…` or a log whose first
line is `/quit` included. A shorter paste is inserted as if you typed it, so one
that starts with `!` is drawn as a shell line and runs in the shell, and one that
starts with `/` runs as a command. Type the `!` yourself to run a long paste in
the shell; a command you type before a long paste, such as `/name `, takes the
paste as its argument.

A file reference such as `@src/main.py` or `@"my notes.md"` is drawn in the
theme's `accent` colour as you type it. Under `NO_COLOR` it is underlined instead.
In shell mode an `@` is plain text for the shell, so it is neither coloured nor
completed: the `@` file menu does not open on a `!` line.
The status line under the input is drawn a little dimmer than your text, so it
reads as a layer under the input. Your theme sets both colours (the `accent` and
`statusline` roles, and `shell` for shell mode; see
[extension-authoring](extension-authoring.md#themes)). The default theme's
dimmer status line is meant for a dark terminal; on a light one, pick the
`light` theme in `/settings` → Theme.

The `read` tool uses 1-based line offsets. Its totals count a final newline as
the end of a line, and include an unterminated last line. For a three-line file,
`offset=3` reads the last line and `offset=4` reports end of file. For a full-file
read, continuation totals agree with the tool's truncation details. Reading an empty
file without an offset returns empty content.

## Develop against the repo

Aelix uses [uv](https://docs.astral.sh/uv/) for environment and dependency
management.

```bash
uv sync                  # create .venv and install all workspace packages (dev included)
uv run pytest            # run the test suite
uv run aelix --help      # the real CLI from a source checkout
```

`python -m aelix` runs a credential-free demo with a mock stream function — it
is **not** the real CLI. Use `aelix` (installed) or `uv run aelix` (from a
checkout).
