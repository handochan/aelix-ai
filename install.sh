#!/bin/sh
# Aelix installer — POSIX sh, no bashisms.
#
#   curl -fsSL https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh | sh
#
# It downloads the release wheels from the GitHub Release, verifies each one
# against the published SHA256SUMS manifest (a hard security gate — any
# mismatch aborts), then installs the `aelix` CLI with uv, PINNED to the exact
# version named by the verified manifest. The pin is what makes the gate
# meaningful: it is the reason the wheels uv installs are the wheels this
# script just verified, rather than whatever an index happens to offer under
# the same name. Third-party dependencies still resolve from PyPI as usual;
# the four first-party wheels come from the checksum-verified download
# (uv --find-links, never --no-index).
#
# Re-running it upgrades while aelix runs (#934, ADR-0322): each release goes to
# a directory of its own under ${XDG_DATA_HOME:-~/.local/share}/aelix/versions,
# and the launcher in uv's tool bin switches to it once it starts; open sessions
# keep their version until restarted. See Step 5a.
#
# Configuration (all optional, via environment):
#   AELIX_VERSION  Pin an exact release tag (e.g. v0.1.0). Default: resolve
#                  the newest release from the GitHub API, a pre-release
#                  included.
#   AELIX_EXTRAS   Extras to install, consumed as aelix[$AELIX_EXTRAS].
#                  Default `tui` (interactive terminal UI), or empty for the
#                  bare CLI.
#   AELIX_REPO     GitHub owner/repo. Default `handochan/aelix-ai`.
#   AELIX_PYTHON   uv interpreter request for the tool environment. Default:
#                  chosen from the release being installed (Step 5, #278) —
#                  `>=3.11,<3.15` for 0.1.0 and later, which pin
#                  openai>=2.7.2 and run on 3.14; `>=3.11,<3.14` for 0.1.0b2
#                  and earlier, whose pinned openai<2.0 dies mid-turn on 3.14
#                  (#262). CI runs 3.11 through 3.14, each a test leg on ubuntu
#                  and windows, and tests/test_ci_python_matrix.py holds the
#                  matrix equal to the newer range.
#                  Set it to override, e.g. AELIX_PYTHON=3.12. An EMPTY
#                  value means the default, not "no constraint" — see
#                  Step 0. Widen it explicitly: AELIX_PYTHON='>=3.11'.
#   UV_VERSION     The uv version Step 2 installs when no uv is on PATH, with
#                  Astral's installer for that version
#                  (https://astral.sh/uv/<UV_VERSION>/install.sh). Default: the
#                  newest. A uv already on PATH is used as it is.
#   GITHUB_TOKEN   Optional; sent as a Bearer token on GitHub API calls to
#                  avoid the 60/hr unauthenticated rate limit.

set -eu

# ── Step 0: preamble ────────────────────────────────────────────────────────
AELIX_VERSION="${AELIX_VERSION-}"
AELIX_EXTRAS="${AELIX_EXTRAS-tui}"
AELIX_REPO="${AELIX_REPO-handochan/aelix-ai}"
# EMPTY MEANS THE DEFAULT for this one knob, and this is the one place in this
# file where that matters. `uv tool install --python ""` does not fail — uv
# IGNORES an empty request and goes back to picking the newest interpreter
# (measured: exit 0, and the environment lands on 3.14.5, which for a release
# up to 0.1.0b2 is the exact state Step 5 exists to prevent). The sibling knobs
# keep a set-but-empty value because it is MEANINGFUL for them (`AELIX_EXTRAS=`
# installs the bare CLI, and the README teaches that spelling), so anyone
# copying that habit onto this variable would silently disarm the gate. Until
# #278 this line was `${AELIX_PYTHON:->=3.11,<3.14}`; the default now depends on
# the release, which is not known until Step 4, so this line only reads the
# knob and Step 5's `[ -n "$AELIX_PYTHON" ] ||` fills an unset OR empty value.
# That is also what install.ps1 does — `if ($env:AELIX_PYTHON)` is false for an
# empty string. To genuinely widen the range, say so: AELIX_PYTHON='>=3.11'.
AELIX_PYTHON="${AELIX_PYTHON-}"
# The two default requests Step 5 chooses between (#278, ADR-0265). Releases
# from 0.1.0 on pin openai>=2.7.2,<3 and run on 3.11 through 3.14, each a CI
# leg. 0.1.0b2 and earlier pin openai<2.0, which dies mid-turn on 3.14 (#262),
# and AELIX_VERSION can still install them.
py_supported='>=3.11,<3.15'
py_before_b3='>=3.11,<3.14'
UV_VERSION="${UV_VERSION-}"
GITHUB_TOKEN="${GITHUB_TOKEN-}"

log() { printf '%s\n' "aelix-install: $*"; }
err() { printf '%s\n' "aelix-install: $*" >&2; }
die() { err "ERROR: $*"; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

tmp="$(mktemp -d)"
# Step 5 sets these (#934): the install lock this run holds, the version directory it
# builds, whether this run has begun its switch, and whether aelix was switched to it.
# A run that stops before the switch removes what it built, so the aelix that was
# installed stays as it was; once its own switch has begun, never a directory the
# launcher or uv's tool path already leads into (a signal can land between the switch
# and `switched=yes`). Links that led there before this run (left dangling, then this
# version pinned) do not keep a build the version check rejected (#934 review round 2).
# Never a lock another install took over.
lock_held=""
new_root=""
switching=""
switched=""
cleanup() {
  if [ -n "$new_root" ] && [ -z "$switched" ] && { [ -z "$switching" ] || ! protected "$new_root"; }; then rm -rf "$new_root"; fi
  new_root=""
  if [ -n "$lock_held" ] && owns_lock; then rm -rf "$lock_held"; fi
  lock_held=""
  rm -rf "$tmp"
}
# The line exits with the status it stopped with, after the cleanup (#461). bash 3.2,
# macOS's /bin/sh, runs the EXIT trap with $? at 0 after an error that stops the shell
# itself (an unset variable under `set -u`, a bad substitution, a readonly variable),
# and a trap that only cleaned up then exited 0 with it: measured with such an error
# injected after these traps, macOS /bin/sh and /bin/bash 3.2.57 exited 0, dash 2,
# busybox sh 2, bash 5.2 1. So a 0 counts only once the script has reached its last
# line, which sets `finished`; before that the line exits 1, what bash 3.2 exits with
# when no trap is set. Any other status is kept as it is: die's 1, INT's 130, TERM's
# 143, HUP's 129, dash's 2.
# Each trap turns `set -e` off before the cleanup. Under it, a removal that failed
# ended the trap there with rm's 1, in place of the status above, and left the
# removals after it undone, the lock and the download directory after the build's
# (an rm that fails, under macOS sh, bash 3.2 and dash: exit 1 for a run that
# stopped with 37, for die, INT, TERM and a finished run; test_install_exit_status.py).
finished=""
trap 'stop_status=$?; set +e; cleanup; if [ "$stop_status" -eq 0 ] && [ -z "$finished" ]; then stop_status=1; fi; exit "$stop_status"' EXIT
# INT, TERM and HUP exit after the cleanup: a trap that only cleans up lets the
# script go on without its download directory and its lock. HUP is a closed terminal
# or ssh session: dash runs no EXIT trap for a signal, so without a HUP trap the
# download directory stayed (measured under dash).
trap 'set +e; cleanup; exit 130' INT
trap 'set +e; cleanup; exit 143' TERM
trap 'set +e; cleanup; exit 129' HUP

# Portable download shim (plain, no auth header): curl preferred, wget fallback.
dl() {
  _url="$1"
  _out="$2"
  if have curl; then
    curl -fSL --retry 3 -o "$_out" "$_url"
  else
    wget -qO "$_out" "$_url"
  fi
}

# GitHub API GET with JSON accept header and optional Bearer token.
api_get() {
  _url="$1"
  _out="$2"
  if have curl; then
    if [ -n "$GITHUB_TOKEN" ]; then
      curl -fSL -H "Accept: application/vnd.github+json" \
        -H "Authorization: Bearer $GITHUB_TOKEN" -o "$_out" "$_url"
    else
      curl -fSL -H "Accept: application/vnd.github+json" -o "$_out" "$_url"
    fi
  else
    if [ -n "$GITHUB_TOKEN" ]; then
      wget -q --header="Accept: application/vnd.github+json" \
        --header="Authorization: Bearer $GITHUB_TOKEN" -O "$_out" "$_url"
    else
      wget -q --header="Accept: application/vnd.github+json" -O "$_out" "$_url"
    fi
  fi
}

# Verify a checksum manifest subset (read on stdin) against files in $tmp.
sha_check_stdin() {
  if have sha256sum; then
    ( cd "$tmp" && sha256sum -c - )
  else
    ( cd "$tmp" && shasum -a 256 -c - )
  fi
}

# python_request_for <version>: the default interpreter request for the aelix
# release <version> (the PEP 440 string Step 5 reads from the verified
# SHA256SUMS, e.g. 0.1.0). The wider range only for a version this can PROVE
# is 0.1.0b3 or later (no 0.1.0b3 was published: 0.1.0 is the first release
# past 0.1.0b2) — N.N.N with an optional aN / bN / rcN, compared as
# numbers, so 0.1.0b10 is after 0.1.0b3. Anything else (a dev or post release,
# a local version, a typo) keeps the older range, which every release ever
# published runs on: failing closed costs 3.14, failing open costs #262.
python_request_for() {
  printf '%s\n' "$1" | awk -v new="$py_supported" -v old="$py_before_b3" '
    $0 !~ /^[0-9]+\.[0-9]+\.[0-9]+((a|b|rc)[0-9]+)?$/ { print old; exit }
    {
      split($0, f, ".")
      match(f[3], /^[0-9]+/)
      patch = substr(f[3], 1, RLENGTH)
      pre = substr(f[3], RLENGTH + 1)
      kind = 3; num = 0
      if (pre ~ /^a/) { kind = 0; num = substr(pre, 2) }
      if (pre ~ /^b/) { kind = 1; num = substr(pre, 2) }
      if (pre ~ /^rc/) { kind = 2; num = substr(pre, 3) }
      split(f[1] " " f[2] " " patch " " kind " " num, got, " ")
      split("0 1 0 1 3", want, " ")
      for (i = 1; i <= 5; i++) {
        if (got[i] + 0 > want[i] + 0) { print new; exit }
        if (got[i] + 0 < want[i] + 0) { print old; exit }
      }
      print new
    }'
}

# ── Step 1: prerequisites ───────────────────────────────────────────────────
if ! have curl && ! have wget; then
  die "need 'curl' or 'wget'. Install one, e.g. 'apt-get install curl' or 'brew install curl'."
fi
if ! have sha256sum && ! have shasum; then
  die "need 'sha256sum' or 'shasum'. On Linux: 'apt-get install coreutils'; macOS ships 'shasum'."
fi

# ── Step 2: uv bootstrap (idempotent) ───────────────────────────────────────
if have uv; then
  log "uv already installed ($(command -v uv))."
else
  log "installing uv (Astral)..."
  _uv_installer="$tmp/uv-install.sh"
  # UV_VERSION picks Astral's installer for that version, which installs it: each
  # installer installs its own version only (APP_VERSION in it). Until #464's fix
  # round this set UV_INSTALL_VERSION for the newest installer, which no Astral
  # installer reads (0.13.12's has no such name; asked for 0.11.19, it installed
  # 0.13.12). https://astral.sh/uv/<version>/install.sh redirects to that release's
  # uv-installer.sh (measured for 0.4.30, 0.5.6 and 0.11.19; a version with no
  # release answers 404).
  _uv_url="https://astral.sh/uv/install.sh"
  if [ -n "$UV_VERSION" ]; then _uv_url="https://astral.sh/uv/$UV_VERSION/install.sh"; fi
  dl "$_uv_url" "$_uv_installer" \
    || die "failed to download the uv installer from $_uv_url."
  # INSTALLER_NO_MODIFY_PATH is left unset so the installer wires PATH.
  # Without HOME the installer looks the home directory up with getent, and with no
  # home found and no directory named it stops: Astral's 0.13.12 under dash, for a uid
  # with no passwd entry and no HOME (Linux docker), on its own
  # "_install_dir_expr: parameter not set", exit 1. The line's message then says HOME
  # is not set (#464 item 1, Codex review Y7); with a home found it goes on, and
  # Step 2's search below says what it could not look in.
  if ! sh "$_uv_installer"; then
    if [ -z "${HOME-}" ]; then
      die "uv install failed, and HOME is not set: the uv installer puts uv in ~/.local/bin unless UV_INSTALL_DIR, CARGO_DIST_FORCE_INSTALL_DIR, UV_UNMANAGED_INSTALL, XDG_BIN_HOME or XDG_DATA_HOME names another directory; set HOME and re-run."
    fi
    die "uv install failed."
  fi
  # Make uv visible to THIS process. Look where the Astral installer actually
  # put it, in ITS order (uv's install.sh, `install()`): UV_INSTALL_DIR, then
  # CARGO_DIST_FORCE_INSTALL_DIR, then UV_UNMANAGED_INSTALL (each a flat dir,
  # or <dir>/bin when it is a cargo home), then XDG_BIN_HOME, then
  # XDG_DATA_HOME/../bin, then ~/.local/bin. Until #279 this looked only at
  # XDG_BIN_HOME and ~/.local/bin, so a custom XDG_DATA_HOME or UV_INSTALL_DIR
  # left uv installed and this script dying with "uv still not found" while
  # naming a directory uv was never put in (measured: XDG_DATA_HOME=~/data puts
  # uv in ~/bin). ~/.local/bin is spelled ${HOME:+...} so this search never
  # expands an unset HOME under `set -u`: a HOME-less environment that names
  # the dir uv went to gets past it. Before #279 that held for XDG_BIN_HOME
  # only; the old ${XDG_BIN_HOME:-$HOME/.local/bin} expanded HOME whenever
  # XDG_BIN_HOME was unset, so UV_INSTALL_DIR without HOME died under set -u
  # (bash: "HOME: unbound variable"; dash: "HOME: parameter not set").
  #
  # Which of <dir> and <dir>/bin comes first is Astral's own rule for a cargo home
  # (its install.sh 0.13.12, lines 1237-1246; install.ps1 0.13.12, lines 411-425): a
  # directory named above that is ${CARGO_HOME:-$HOME/.cargo} gets the cargo-home
  # layout, uv in <dir>/bin, and any other the flat one, uv in <dir>. Until #462's fix
  # round <dir> came first for every one, so a stale <dir>/uv beat the uv just put in
  # a cargo home's bin (Codex review Y5). The other place stays in the list: Astral's
  # installers before 0.5.0, which UV_VERSION can ask for, put UV_INSTALL_DIR's uv in
  # <dir>/bin, and with nothing named, in the cargo home's bin (0.4.30, lines
  # 1003-1008 and 1048-1070), the last place here. A uv is a file: `-x` alone also
  # holds for a directory named uv (a checkout of uv's source in UV_INSTALL_DIR).
  _uv_bin=""
  _uv_tried=""
  _uv_cargo="${CARGO_HOME:-${HOME-}/.cargo}"
  for _d in "${UV_INSTALL_DIR-}" "${CARGO_DIST_FORCE_INSTALL_DIR-}" \
            "${UV_UNMANAGED_INSTALL-}" "${XDG_BIN_HOME-}" \
            "${XDG_DATA_HOME:+$XDG_DATA_HOME/../bin}" "${HOME:+$HOME/.local/bin}" \
            "${CARGO_HOME:-${HOME:+$HOME/.cargo}}"; do
    [ -n "$_d" ] || continue
    _c1="$_d"
    _c2="$_d/bin"
    if [ "$_d" = "$_uv_cargo" ]; then _c1="$_d/bin"; _c2="$_d"; fi
    for _c in "$_c1" "$_c2"; do
      _uv_tried="$_uv_tried '$_c'"
      if [ -f "$_c/uv" ] && [ -x "$_c/uv" ]; then _uv_bin="$_c"; break 2; fi
    done
  done
  # Without HOME there is no ~/.local/bin to look in, and with none of the variables
  # above set either, the list was empty: "(looked in:)" (#464). The message says why.
  # (Astral's installer then takes the home directory from `getent passwd`, which
  # this script does not read: Step 5 stops without HOME or XDG_DATA_HOME anyway.)
  if [ -z "$_uv_bin" ]; then
    if [ -n "${HOME-}" ]; then
      die "uv still not found after install (looked in:$_uv_tried); add the directory the uv installer named above to PATH and re-run."
    elif [ -n "$_uv_tried" ]; then
      die "uv still not found after install (looked in:$_uv_tried; not in ~/.local/bin, because HOME is not set); add the directory the uv installer named above to PATH, or set HOME, and re-run."
    fi
    die "uv still not found after install: HOME is not set, and neither is any of UV_INSTALL_DIR, CARGO_DIST_FORCE_INSTALL_DIR, UV_UNMANAGED_INSTALL, XDG_BIN_HOME and XDG_DATA_HOME, which name where the uv installer puts uv, so there was no directory to look in; set HOME and re-run."
  fi
  PATH="$_uv_bin:$PATH"
  export PATH
  have uv || die "uv still not found after install; add '$_uv_bin' to PATH and re-run."
fi

# ── Step 3: resolve the release tag ─────────────────────────────────────────
if [ -n "$AELIX_VERSION" ]; then
  tag="$AELIX_VERSION"
  log "using pinned release tag: $tag"
else
  log "resolving the newest release from GitHub..."
  api_get "https://api.github.com/repos/$AELIX_REPO/releases" "$tmp/releases.json" \
    || die "failed to query the GitHub releases API for '$AELIX_REPO'.
  Unauthenticated GitHub API calls are limited to 60/hr PER IP, so this is
  usually an HTTP 403 rate-limit on a shared address (CI runner, corporate
  NAT, VPN) rather than a missing repo. Two escapes, either one is enough:
    - set GITHUB_TOKEN=<a token> to lift the limit (any scope; a fine-grained
      token with no permissions works, the releases list is public), or
    - set AELIX_VERSION=vX.Y.Z to pin the tag and skip this API call entirely
      (the download + checksum steps below use no API at all)."
  # The list endpoint is newest-first and INCLUDES pre-releases (unlike
  # /releases/latest), so the first tag_name is the newest release, a
  # pre-release included.
  tag="$(grep -m1 '"tag_name"' "$tmp/releases.json" | sed 's/.*: *"\(.*\)".*/\1/')"
  [ -n "$tag" ] || die "could not resolve a release tag; pin one with AELIX_VERSION=vX.Y.Z."
  log "newest release tag: $tag"
fi

# ── Step 4: download + verify (the integrity gate) ──────────────────────────
base="https://github.com/$AELIX_REPO/releases/download/$tag"

log "downloading SHA256SUMS..."
dl "$base/SHA256SUMS" "$tmp/SHA256SUMS" \
  || die "SHA256SUMS not found for '$tag' at $base — is the Release published?"

# The four first-party wheels are pure py3-none-any; sdists are not needed.
awk '$2 ~ /^aelix.*\.whl$/ {print $2}' "$tmp/SHA256SUMS" > "$tmp/.wheels"
[ -s "$tmp/.wheels" ] || die "no 'aelix*.whl' entries in SHA256SUMS for '$tag'."

while IFS= read -r name; do
  [ -n "$name" ] || continue
  log "downloading $name..."
  dl "$base/$name" "$tmp/$name" || die "failed to download $name from $base."
  _line="$(grep "  ${name}\$" "$tmp/SHA256SUMS")" \
    || die "SECURITY: $name is absent from SHA256SUMS; aborting."
  if printf '%s\n' "$_line" | sha_check_stdin >/dev/null; then
    log "verified $name"
  else
    die "SECURITY: checksum mismatch for $name; aborting."
  fi
done < "$tmp/.wheels"

# ── Step 5: install (hybrid: local verified wheels + PyPI for the rest) ──────
# The version pin below is LOAD-BEARING, not cosmetic. --find-links only ADDS
# candidates; the PyPI index stays enabled (third-party deps need it), and uv
# then resolves the best candidate across BOTH sources. Requesting the bare
# name `aelix` therefore lets a PyPI release of that name outrank the local
# wheels — and the SHA256SUMS gate in Step 4 would have verified artifacts that
# this very command discards. Pinning to the exact version named by the
# verified manifest is what closes that gap: only the checksum-verified wheel
# can satisfy `==$version`.
#
# The version is parsed from the wheel FILENAME, never from the tag: a tag is
# `v0.1.0-beta.1` while PEP 440 normalizes the same release to `0.1.0b1`, so
# the tag is not a usable version specifier. The meta-package wheel is
# `aelix-<VER>-py3-none-any.whl`; its siblings escape the hyphen in their
# distribution name to an underscore (`aelix_ai-…`, `aelix_agent_core-…`,
# `aelix_coding_agent-…`), so an `aelix-` prefix matches the meta-package
# alone. A PEP 440 version can never itself contain a hyphen, which is what
# makes the `-`-delimited field split unambiguous.
version="$(awk '$2 ~ /^aelix-[^-]+-py3-none-any\.whl$/ {
                  split($2, f, "-"); print f[2]; exit
                }' "$tmp/SHA256SUMS")"
[ -n "$version" ] || die "could not parse the aelix version from SHA256SUMS for '$tag' (no 'aelix-<version>-py3-none-any.whl' entry)."

if [ -n "$AELIX_EXTRAS" ]; then
  target="aelix[$AELIX_EXTRAS]==$version"
else
  target="aelix==$version"
fi

# The interpreter request: AELIX_PYTHON when it is set and non-empty, else the
# default for THIS release (see WHICH RANGE below).
[ -n "$AELIX_PYTHON" ] || AELIX_PYTHON="$(python_request_for "$version")"

log "installing $target with uv (version pinned from the verified SHA256SUMS)..."
log "interpreter request: $AELIX_PYTHON"
# --find-links ADDS the four checksum-verified local wheels as candidates; the
# default PyPI index stays enabled so third-party dependencies resolve. Never
# use --no-index (it would make transitive deps unresolvable). Since #934 every
# install builds in a directory of its own that did not exist before (Step 5a
# below); --force is what lets the add-back further down install into that same
# new directory again.
#
# --python IS THE INTERPRETER GATE (#263). `uv tool install` consults NEITHER
# .python-version (3.12) NOR uv.lock — it resolves an interpreter fresh, and it
# takes the NEWEST one it can find. Measured on a box carrying 3.11 through
# 3.14: the unflagged `uv tool install --force aelix==0.1.0b2` built its
# environment on Python 3.14.5, an interpreter CI has never executed. There
# `openai<2.0` dies, because 3.14 made `typing.Union[...]` slotted while
# openai/_models.py:697 still writes an attribute onto it:
#
#   AttributeError: 'typing.Union' object has no attribute '__discriminator__'
#                   and no __dict__ for setting new attributes          (#262)
#
# That failure is LATENT, which is why no smoke test caught it: construct_type
# validates the union through pydantic FIRST and only falls through to that
# write when validation fails. So `-p "say OK"` SUCCEEDS on 3.14 and a real
# agent turn does not — measured both ways against the model in #262.
#
# A RANGE, not `--python 3.13`: a single version forces a download even on a
# box where 3.12 is installed and fine. With the range uv takes any local
# interpreter inside it, and downloads only when it has none (measured both
# ways, on the 3.11-3.13 range).
#
# THIS FLAG IS PERMANENT, NOT A STOPGAP. An earlier draft of this comment said
# the opposite — that #192's `requires-python` bound would retire it — and that
# was measured on the wrong path and is false. `uv tool install` chooses the
# interpreter BEFORE it resolves, so a published wheel's own Requires-Python
# ceiling never steers it. Against a wheel declaring `Requires-Python:
# <3.14,>=3.11`, on a box carrying 3.11 through 3.14:
#
#   uv tool install --find-links <dir> pkg==0.1.0  -> 3.14.5, exit 0, and the
#                                                     package IMPORTS there
#   uv tool install <the .whl file>                -> 3.14.5
#   uv tool install <a local project dir>          -> 3.13.13  <- the only one
#   pip install --find-links <dir> pkg             -> refuses, "requires a
#                                                     different Python"
#
# The first line is this script's path. Only the project-directory path reads
# the ceiling, and no user of this script takes it. A `requires-python` bound
# is still worth having — it is what makes `pip install aelix` refuse cleanly
# instead of breaking later; #192 left it to #278 — but it does not retire
# this flag.
#
# WHICH RANGE (#278, ADR-0265). 3.14 is supported from 0.1.0 on: that release
# pins openai>=2.7.2, the first openai that does not write onto typing.Union, and
# CI runs 3.14 on ubuntu and windows. But this script installs whatever
# AELIX_VERSION names, and 0.1.0b2 carries openai<2.0 forever — a default that
# simply widened would hand a pinned AELIX_VERSION=v0.1.0-beta.2 install exactly
# the crash this flag was added to stop. So the request is derived from the
# release being installed: python_request_for gives `>=3.11,<3.15` to 0.1.0b3
# and later and keeps `>=3.11,<3.14` for anything older or unparseable. The
# version is the one parsed above from the VERIFIED manifest, never the tag.
#
# THE EXTENSIONS IN THE CURRENT ENVIRONMENT (#926, ADR-0321). `uv tool install
# --force` rebuilds the tool environment from its uv-receipt.toml, and every `uv
# tool` operation leaves exactly what the receipt names: an extension `aelix
# extension install` put there with `uv pip install` is not in it, so a re-run of
# this line used to delete every extension (measured on uv 0.11.19 and 0.13.10 —
# with and without --force, and `uv tool upgrade` too; only `--with` requirements
# survive). So before the install, the current environment's OWN python reads
# what it holds (carry.py below, `collect`): the receipt's other requirements and
# each installed distribution with an `aelix.extensions` entry point, as the
# requirement that reproduces it (a git commit, a directory or file that still
# exists, else name==version). They go to the install as --with-requirements,
# so they land in the new receipt too. After it, the NEW environment's python
# (`check`) keeps an extension only when the bytes of its files hash as before: a
# name==version an index answered with other files is taken out again. When the
# install fails with them, aelix is installed alone and they are added back one
# at a time, so one extension uv cannot install with this release leaves the
# others in; each one left out is named. An extension never fails the update.
# Since #934 every one of those installs goes into the NEW version directory
# (Step 5a), and the current environment is only read.
#
# THE RELEASE'S OWN PRE-RELEASES (#932). uv before 0.12 resolves with the
# prerelease mode if-necessary-or-explicit: it takes a pre-release only for a
# requirement that names one, or for a package that has no final release at all.
# aelix==0.1.0b2 pins aelix-agent-core==0.1.0b2 in its own metadata, which is not a
# requirement of this command, and since 0.1.0 is on PyPI every aelix name has a
# final release, so with uv 0.11.19 a downgrade to v0.1.0-beta.2 stopped with "No
# solution found ... pre-releases weren't enabled" and exit 1. uv 0.12 made
# if-necessary the default, which resolves it. So every install below takes
# --constraints with each wheel Step 4 verified, at its version (constraints.txt):
# with them uv 0.11.19 and 0.13.12 both install 0.1.0b2 (measured for #932), and
# no other package may take a pre-release, as every third-party dependency could
# under --prerelease=allow; --prerelease-package is not in uv 0.11.19. Not --with:
# that is a requirement in the receipt, which the carry above would hand to the
# next install. uv writes the constraints into uv-receipt.toml as requirements,
# not as the file's path (measured on 0.11.19 and 0.13.12), so the file goes with
# $tmp. The rest of #932's fix round is at install_aelix below: which uv takes the
# flag, the working directory, the caller's UV_CONSTRAINT and the four names.
#
# ── Step 5a: a new version beside the running one (#934, ADR-0322) ───────────
# Until #934 this step ran `uv tool install --force` on the one tool environment,
# and uv (from 0.11.0) deletes that environment entry by entry before it builds
# the new one, with no rollback (uv 0.13.10 crates/uv-tool/src/lib.rs
# create_environment, crates/uv-fs/src/lib.rs remove_virtualenv). On Windows a
# running aelix holds its files and the deletion stopped half-way with os error 5
# or 32, leaving neither version working (#934's table); on POSIX it deleted the
# files a running session still imports from. So the install never touches the
# environment that runs; an open session keeps its version until it is restarted:
#
# * each install builds a NEW directory, $vroot/<version> (or <version>.<k>, the
#   first k free), with UV_TOOL_DIR and UV_TOOL_BIN_DIR pointing into it;
# * only when that environment's own `aelix --version` prints the version it was
#   built for, the launcher in uv's tool bin is switched to it: a symlink straight
#   to $vroot/<name>/aelix/bin/aelix, replaced with rename(2). That script's
#   shebang names its own directory's python, so a session runs from the real path
#   of its version. uv's tool path ($(uv tool dir)/aelix) becomes a symlink to the
#   same environment, for the next install to find it (`uv tool list` lists no tool
#   whose directory is a link, ADR-0322 M11).
#   Nothing runs through that symlink: Python does not resolve a venv path through
#   one, so a session started through it imports from whatever it points at later
#   (measured on macOS for #934, ADR-0322 M7);
# * after the switch, and only then, a version directory, or a pre-#934 tool
#   directory moved aside, is deleted when no process runs from it (a `ps` command
#   line, or on macOS a process's initial environment, that names a path under it)
#   and neither the launcher nor uv's tool path leads into it (compared as physical
#   paths, `cd -P`); one that is in use stays for a later install;
# * one install at a time: mkdir "$vroot/.lock", with the installer's pid inside,
#   taken before the current layout is read; each deletion and the switch first
#   check that the pid is still this one's.
# A pre-#934 install (uv's tool path is a real directory) is moved aside and
# replaced by the symlink when nothing runs from it. While something does, the
# launcher still switches, and the old directory stays where it is (a running
# session imports from it) until an install after those sessions end.
#
# uv runs from the directory the line runs in, as before #932, and takes the
# constraints file by its full path, except where uv cannot read that path: uv before
# 0.13.0 splits a --constraints value at spaces, as it splits UV_CONSTRAINT (measured:
# 0.11.19 read '<dir with spaces>/constraints.txt' as three files and 0.12.23 split it,
# 0.13.0 and 0.13.12 read it whole; a --with-requirements or --find-links path with a
# space was read whole), and $tmp has a space wherever TMPDIR does on Linux (macOS's
# mktemp -d put it under /var/folders with TMPDIR set, measured). For that uv and
# such a $tmp ($uv_cd, below) uv runs from $tmp and takes the file by its name there
# (#932's fix round, Codex review Y1), and the relative paths uv would read against
# the line's directory are made full first:
# AELIX_PYTHON when it names an interpreter by its path, UV_PYTHON_INSTALL_DIR, and the
# caller's UV_CONSTRAINT entries (below). Running every install from $tmp broke the
# last two (verify N1: a relative UV_CONSTRAINT made full under a directory with a
# space, which uv split; N2: a relative UV_PYTHON_INSTALL_DIR put the interpreter in
# $tmp, which the cleanup removed after a "done"). From $tmp uv reads no project
# configuration: `uv tool` takes the user's and the system's only (uv
# crates/uv/src/lib.rs, "For commands that operate at the user-level, ignore local
# configuration", 0.11.19 line 287, 0.13.12 line 326; measured on 0.5.5, 0.5.6,
# 0.11.19 and 0.13.12 with a uv.toml and a pyproject.toml [tool.uv] planted in and
# above the working directory, which `uv pip compile` there read), so nothing in $tmp
# or above it changes the install. The subshell keeps the cd, IFS and set -f to
# itself; $uv_constraints is one argument per line (below).
install_aelix() (
  if [ -n "$uv_cd" ]; then
    case "$AELIX_PYTHON" in /*) ;; */*) AELIX_PYTHON="$PWD/$AELIX_PYTHON" ;; esac
    case "${UV_PYTHON_INSTALL_DIR-}" in ''|/*) ;; *) UV_PYTHON_INSTALL_DIR="$PWD/$UV_PYTHON_INSTALL_DIR"; export UV_PYTHON_INSTALL_DIR ;; esac
    cd "$tmp" || exit 1
  fi
  IFS='
'
  set -f
  UV_TOOL_DIR="$new_root" UV_TOOL_BIN_DIR="$new_root/bin" PATH="$new_root/bin:$PATH" \
    uv tool install --force --find-links "$tmp" $uv_constraints --python "$AELIX_PYTHON" "$target" "$@"
)
# The release's four distributions, each at the release's version when Step 4
# verified a wheel of it at that version (Codex review Y4); a name with none gets no
# line, which is how the line installed it before #932, and any other wheel the
# manifest lists (one named like an extension, a second version of a name) adds none.
# <name>==<version> from the file name, the name's underscores back to hyphens
# (aelix_agent_core-0.1.0b2-py3-none-any.whl gives aelix-agent-core==0.1.0b2); a
# PEP 440 version has no hyphen (see above).
awk -v v="$version" '{ split($0, f, "-") } f[2] == v && (f[1] == "aelix" || f[1] == "aelix_agent_core" || f[1] == "aelix_ai" || f[1] == "aelix_coding_agent") { n = f[1]; gsub(/_/, "-", n); print n "==" v }' "$tmp/.wheels" > "$tmp/constraints.txt"
# uv's version, read once: `uv tool install` takes --constraints from uv 0.5.6 on
# (0.5.5's --help has none; uv 0.5.5 stopped the line with "unexpected argument
# '--constraints' found" where the line before #932 installed v0.1.1: verify F1, Codex
# review Y3). With an older uv, or one whose version cannot be read, the line installs
# as it did before #932 and says so.
uv_version="$(uv --version 2>/dev/null </dev/null | awk 'NR == 1 && $1 == "uv" && $2 ~ /^[0-9]+\.[0-9]+\.[0-9]+/ { print $2 }')" || uv_version=""
uv_constraints=""
uv_cd=""
if [ -n "$uv_version" ] && printf '%s\n' "$uv_version" | awk -F. '{ exit !($1 + 0 > 0 || $2 + 0 > 5 || ($2 + 0 == 5 && $3 + 0 >= 6)) }'; then
  # The file by its full path; by its name from $tmp only where a uv before 0.13.0
  # would split that path at a space (install_aelix above).
  uv_constraints="--constraints
$tmp/constraints.txt"
  case "$tmp/constraints.txt" in
    *' '*)
      if printf '%s\n' "$uv_version" | awk -F. '{ exit !($1 + 0 == 0 && $2 + 0 < 13) }'; then
        uv_cd=yes
        uv_constraints="--constraints
constraints.txt"
      fi ;;
  esac
  # uv reads UV_CONSTRAINT only when no --constraints is given (measured on 0.5.6,
  # 0.11.19 and 0.13.12), so each of the caller's entries goes on as one more, split
  # at spaces as uv splits it (0.11.19 and 0.13.12 both split UV_CONSTRAINT; Codex
  # review Y2), as given, so uv reads a relative one against the line's directory as
  # it reads UV_CONSTRAINT; where uv runs from $tmp a relative one is made absolute
  # against that directory first.
  while IFS= read -r _c; do
    [ -n "$_c" ] || continue
    if [ -n "$uv_cd" ]; then case "$_c" in /*|*://*) ;; *) _c="$PWD/$_c" ;; esac; fi
    uv_constraints="$uv_constraints
--constraints
$_c"
  done <<AELIX_UV_CONSTRAINT
$(printf '%s\n' "${UV_CONSTRAINT-}" | tr ' ' '\n')
AELIX_UV_CONSTRAINT
elif [ -n "$uv_version" ]; then
  log "uv $uv_version has no --constraints for 'uv tool install' (uv 0.5.6 and later have it), so this installs as the line did before #932, and a pre-release of aelix may not resolve with it: 'uv self update', or the package manager that installed uv, gives a newer uv."
else
  log "'uv --version' did not give a version, so this installs without --constraints, as the line did before #932, and a pre-release of aelix may not resolve: a uv from 0.5.6 on takes them ('uv self update')."
fi
tool_dir="$(uv tool dir </dev/null)" \
  || die "'uv tool dir' failed, so this installer cannot tell where aelix is installed."
bin_dir="$(uv tool dir --bin </dev/null)" \
  || die "'uv tool dir --bin' failed, so this installer cannot tell where the aelix launcher goes."
tool_link="$tool_dir/aelix"
park_root="$(dirname "$tool_dir")"
if [ -n "${XDG_DATA_HOME-}" ]; then
  vroot="$XDG_DATA_HOME/aelix/versions"
elif [ -n "${HOME-}" ]; then
  vroot="$HOME/.local/share/aelix/versions"
else
  die "neither XDG_DATA_HOME nor HOME is set, so there is no place to keep aelix's versions."
fi
# physical <dir>: <dir> with every symlink in it resolved (`cd -P`), so two spellings
# of one directory (a trailing slash, a symlinked parent) compare equal; nothing when
# it is empty or not a directory this shell can enter. Always exits 0 (`set -e`): the
# caller reads the emptiness.
physical() { if [ -n "$1" ]; then (cd -P "$1" 2>/dev/null && pwd -P) || true; fi; }
# launcher_env: the environment the launcher in uv's tool bin runs, as a physical
# path: two levels above the script it is a symlink to (this layout's launcher and
# uv's own). Nothing when it is not a symlink or leads nowhere.
launcher_env() {
  _t="$(readlink "$bin_dir/aelix" 2>/dev/null)" || return 0
  case "$_t" in /*) ;; *) _t="$bin_dir/$_t" ;; esac
  physical "$(dirname "$(dirname "$_t")")"
}
# protected <dir>: true when the launcher or uv's tool path leads into <dir>, compared
# as physical paths: what aelix runs now, which no step here deletes, whatever its
# receipt says or however its path was spelled (#934 review: a trailing slash on
# XDG_DATA_HOME, or an environment with no uv-receipt.toml, made the current version
# look like an old one). A <dir> that cannot be resolved counts as protected.
protected() {
  _pd="$(physical "$1")"
  [ -n "$_pd" ] || return 0
  for _e in "$(launcher_env)" "$(physical "$tool_link")"; do
    case "$_e/" in "$_pd/"*) return 0 ;; esac
  done
  return 1
}
# owns_lock: the install lock still names this run's pid. A run whose lock another
# install took over (it judged this one gone) switches nothing and deletes nothing.
owns_lock() {
  [ -n "$lock_held" ] && [ "$(cat "$lock_held/pid" 2>/dev/null || true)" = "$$" ]
}
# holders <dir>: each process whose command line names a path under <dir> (or under
# its physical path), as its pid and command line; this shell's own left out. A
# Python session's argv holds the interpreter path its shebang named. On macOS the
# listing also carries each process's initial environment (`ps -E`, this user's
# processes): a framework-build Python (Homebrew's, python.org's, Apple's) re-spawns
# itself as .../Python.app/Contents/MacOS/Python, so its argv names no path under the
# version, and passes the interpreter it was started as in __PYVENV_LAUNCHER__, which
# Python then takes out of os.environ but `ps -E` still shows (measured for #934,
# ADR-0322). Linux without ps (a slim container image has none) reads /proc instead.
# Exits 2 when neither lists the processes, and every caller then keeps <dir>.
holders() {
  _envs=""
  if [ "$(uname -s 2>/dev/null)" = Darwin ]; then _envs="-E"; fi
  if _all="$(ps -A -ww $_envs -o pid= -o args= 2>/dev/null </dev/null)" && [ -n "$_all" ]; then
    :
  elif [ -z "$_envs" ] && [ -r /proc/self/cmdline ]; then
    _all="$(for _c in /proc/[0-9]*/cmdline; do
      _p="${_c#/proc/}"
      printf '%s %s\n' "${_p%/cmdline}" "$(tr '\000' ' ' < "$_c" 2>/dev/null)"
    done)"
    [ -n "$_all" ] || return 2
  else
    return 2
  fi
  _pd="$(physical "$1")"
  printf '%s\n' "$_all" | D="$1/" P="${_pd:+$_pd/}" ME="$$" \
    awk '(index($0, ENVIRON["D"]) || (ENVIRON["P"] != "" && index($0, ENVIRON["P"]))) && $1 != ENVIRON["ME"]'
}
# installed_version <env dir>: the aelix version its own dist-info names, or nothing.
installed_version() {
  for _i in "$1"/lib/python*/site-packages/aelix-*.dist-info; do
    if [ -d "$_i" ]; then _v="${_i##*/aelix-}"; printf '%s\n' "${_v%.dist-info}"; return 0; fi
  done
}
# read_current: the environment aelix runs from now (cur_env, as a physical path) and
# its version: where the launcher leads, else where uv's tool path leads (a symlink
# into the versions, or the real directory an install before #934 made). One without
# a uv-receipt.toml is not read as an aelix install (#934's failure left some half
# deleted); `protected` still keeps it.
cur_env=""
cur_version=""
read_current() {
  cur_env=""
  for _e in "$(launcher_env)" "$(physical "$tool_link")"; do
    if [ -n "$_e" ] && [ -f "$_e/uv-receipt.toml" ]; then cur_env="$_e"; break; fi
  done
  cur_version=""
  if [ -n "$cur_env" ]; then cur_version="$(installed_version "$cur_env")"; fi
}
# unchanged: what a stopped install leaves, for its last line.
unchanged() {
  if [ -n "$cur_version" ]; then
    printf '%s' "aelix $cur_version is still installed and unchanged."
  elif [ -n "$cur_env" ] || [ -n "$(launcher_env)$(physical "$tool_link")" ]; then
    printf '%s' "The aelix installed before is still installed and unchanged."
  else
    printf '%s' "Nothing was installed."
  fi
}
# die_install: uv could not build the new version. The interpreter hint only when
# no interpreter inside the request is installed here (#934): it used to follow
# every failure, os error 5 included, and point away from the cause. It starts on a
# line of its own (after_uv): uv's last hint may not end its line.
die_install() {
  after_uv
  _why="uv tool install failed for '$target' (interpreter request: '$AELIX_PYTHON'); uv's message is above."
  if ! uv python find "$AELIX_PYTHON" >/dev/null 2>&1 </dev/null; then
    _why="$_why No Python inside that request is installed here, and uv did not download one (managed downloads off with UV_PYTHON_DOWNLOADS=never, or no network): install one, or set AELIX_PYTHON — but read Step 5 first: a release up to 0.1.0b2 pins openai<2.0, which dies mid-turn on 3.14 (#262)."
  fi
  die "$_why $(unchanged)"
}
# take_lock: one install at a time. A lock whose pid is alive stops this one; one
# whose owner is gone (killed, or the machine restarted) is taken over: only while it
# still names that owner, and given back when what was moved names a live one (two
# installs that found one stale lock at once). $vroot becomes its physical path.
take_lock() {
  mkdir -p "$vroot" || die "cannot create $vroot. $(read_current; unchanged)"
  vroot="$(physical "$vroot")"
  [ -n "$vroot" ] || die "cannot enter the directory for aelix's versions. $(read_current; unchanged)"
  _waited=0
  _nolock=0
  while ! mkdir "$vroot/.lock" 2>/dev/null; do
    if [ ! -e "$vroot/.lock" ] && [ ! -L "$vroot/.lock" ]; then
      # Not another install's lock: this directory takes no lock (read-only, full).
      _nolock=$((_nolock + 1))
      [ "$_nolock" -lt 3 ] || die "cannot create the install lock $vroot/.lock. $(read_current; unchanged)"
      continue
    fi
    _owner="$(cat "$vroot/.lock/pid" 2>/dev/null || true)"
    if [ -n "$_owner" ] && kill -0 "$_owner" 2>/dev/null; then
      die "another aelix install is running (pid $_owner); run this line again when it has finished (if none is, remove $vroot/.lock). $(read_current; unchanged)"
    fi
    if [ -z "$_owner" ] && [ "$_waited" -lt 3 ]; then
      # Its owner may not have written its pid yet.
      _waited=$((_waited + 1))
      sleep 1
      continue
    fi
    [ "$(cat "$vroot/.lock/pid" 2>/dev/null || true)" = "$_owner" ] || continue
    log "taking over the install lock ${_owner:+of pid $_owner }that no running install holds."
    if mv "$vroot/.lock" "$vroot/.lock-stale-$$" 2>/dev/null; then
      _moved="$(cat "$vroot/.lock-stale-$$/pid" 2>/dev/null || true)"
      if [ "$_moved" != "$_owner" ] && [ -n "$_moved" ] && kill -0 "$_moved" 2>/dev/null; then
        if [ ! -e "$vroot/.lock" ]; then mv "$vroot/.lock-stale-$$" "$vroot/.lock" 2>/dev/null || true; fi
        die "another aelix install is running (pid $_moved); run this line again when it has finished. $(read_current; unchanged)"
      fi
      rm -rf "$vroot/.lock-stale-$$"
    else
      _nolock=$((_nolock + 1))
      [ "$_nolock" -lt 3 ] || die "cannot take over the install lock $vroot/.lock. $(read_current; unchanged)"
    fi
  done
  lock_held="$vroot/.lock"
  printf '%s\n' "$$" > "$vroot/.lock/pid"
}
# gc <keep>: delete each version directory but <keep>, and each pre-#934 tool
# directory moved aside, that the launcher and uv's tool path do not lead into and no
# process runs from; while this run holds the lock.
gc() {
  for _d in "$vroot"/* "$park_root"/.aelix-legacy-*; do
    if [ ! -d "$_d" ] || [ -L "$_d" ] || [ "$_d" = "$vroot/$1" ]; then continue; fi
    if protected "$_d"; then continue; fi
    _h="$(holders "$_d")" || continue
    [ -z "$_h" ] || continue
    if ! owns_lock; then
      log "another install took over the install lock; this one deletes no old version."
      return 0
    fi
    rm -rf "$_d" 2>/dev/null || log "could not delete all of $_d; the next install tries again."
  done
}
# Under the lock, so an install that switched while this one waited for it is read as
# the current one (#934 review: read before the lock, a just-switched version looked
# old to this run).
take_lock
read_current
new_name="$version"
_k=0
# mkdir picks the name, so two installs never build in one directory.
while ! mkdir "$vroot/$new_name" 2>/dev/null; do
  if [ ! -e "$vroot/$new_name" ] && [ ! -L "$vroot/$new_name" ]; then die "cannot create $vroot/$new_name. $(unchanged)"; fi
  _k=$((_k + 1))
  new_name="$version.$_k"
done
new_root="$vroot/$new_name"
new_env="$new_root/aelix"
log "installing into $new_root; the aelix that runs now is not touched until the new one works."
carry="$tmp/carry"
mkdir "$carry"
cat > "$tmp/carry.py" <<'AELIX_CARRY_PY'
import base64
import hashlib
import importlib.metadata
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from urllib.request import url2pathname

# #926, ADR-0321. `uv tool install --force` rebuilds the aelix tool environment from
# its uv-receipt.toml, and an extension that `aelix extension install` put there is
# not in that receipt, so the reinstall dropped it. This program runs twice. It
# writes the requirements the installer hands to `--with-requirements` (uv records
# each one in the new receipt) and, line for line, what to print when one is not
# carried.
#   collect <env dir> <state dir>   on the CURRENT environment's python: every receipt
#     requirement besides aelix that is still installed, and every installed
#     distribution with an `aelix.extensions` entry point, as a requirement that
#     reproduces it (PEP 610 direct_url.json: a git commit, a directory or file that
#     still exists, else name==version), with the extras and marker the receipt asked
#     for it with. What cannot be read or reproduced is named and left out, and no
#     one file stops the others; one whose METADATA cannot be read is named from its
#     directory. A walk of the environment that breaks part-way says so, and names
#     nothing past where it broke.
#   check <state dir> <requirements file>   on the NEW environment's python, for the
#     requirements that install took: an extension is kept only when the bytes of
#     the files its RECORD lists hash as they did before and its entry points,
#     Requires-Dist and Provides-Extra read as they did, so a carried name==version
#     that an index answered with other files or other metadata is taken out.
#   final <state dir> <carried requirements file>   on the NEW environment's python,
#     after the last install: names each extension collect read that is there
#     although it was not carried (something installed requires it), and lists every
#     extension there, which decides whether `aelix extension verify` runs (#936).
# Standard library only, Python 3.11+, ASCII only. install.sh and install.ps1 carry
# the same copy; tests/packaging_gate/test_install_carry.py holds them equal.

GROUP = "aelix.extensions"
FIRST_PARTY = {"aelix", "aelix-ai", "aelix-agent-core", "aelix-coding-agent", "aelix-server"}
WINDOWS = os.name == "nt"
INDEX_NOTE = " (from PyPI or an index `aelix extension source add` registered; add --index-url <index> for another)"
# When uv could not install one with the release, alone or beside the ones before it.
# The shell puts the release's version in for @VERSION@.
FAILED = " - uv could not install it with aelix @VERSION@ (its message is above)"
NO_COMMAND = ", so there is no command that reinstalls it here"


def canon(name):
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def say(line):
    print("aelix-install: " + line, flush=True)


def quote(text):
    if WINDOWS:
        return "'" + text.replace("'", "''") + "'"
    return "'" + text.replace("'", "'\"'\"'") + "'"


def file_uri(path):
    # uv reads a %23 in a file URI as '#' and then as a fragment (uv 0.11.19).
    if "#" in str(path):
        return None
    return Path(path).as_uri()


def url_path(url):
    parts = urlsplit(url)
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        return None
    return url2pathname(parts.path)


def env_python(env_dir):
    if WINDOWS:
        return os.path.join(env_dir, "Scripts", "python.exe")
    return os.path.join(env_dir, "bin", "python")


def uv_pip(env_dir, line):
    head = "uv pip install --python " + quote(env_python(env_dir)) + " "
    if line.startswith("-e "):
        return head + "-e " + quote(line[3:])
    return head + quote(line)


def stem_of(dist):
    """The dist-info directory's own name (name-version), when its METADATA is unreadable."""
    path = getattr(dist, "_path", None)  # PathDistribution's directory; it has no public name
    base = os.path.basename(str(path)) if path is not None else ""
    for suffix in (".dist-info", ".egg-info"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def unreadable(exc):
    return ("this installer could not read it (" + type(exc).__name__ + "), so there is no command"
            " to reinstall it from here")


def is_extension(dist):
    try:
        return any(ep.group == GROUP for ep in dist.entry_points)
    except Exception:  # an entry_points.txt importlib cannot parse: its text decides
        try:
            return "[" + GROUP + "]" in (dist.read_text("entry_points.txt") or "")
        except Exception:
            return False


def path_pins():
    agent = os.environ.get("AELIX_CODING_AGENT_DIR") or os.path.join(
        os.path.expanduser("~"), ".aelix", "agent"
    )
    out = {}
    try:
        with open(os.path.join(agent, "extension_pins.json"), encoding="utf-8") as fh:
            pins = json.load(fh).get("pins")
        for identity, pin in pins.items():
            if isinstance(pin, dict) and pin.get("kind") == "path" and isinstance(pin.get("sha256"), str):
                out.setdefault(os.path.basename(identity), []).append((identity, pin["sha256"]))
    except Exception:  # no pins, or a file aelix wrote in another shape: no original to find
        pass
    return out


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def from_receipt(entry):
    """A uv receipt requirement -> a requirements-file line, or None."""
    name = str(entry["name"])
    extras = entry.get("extras") or []
    extra = "[" + ",".join(extras) + "]" if extras else ""
    marker = entry.get("marker")
    tail = " ; " + marker if isinstance(marker, str) and marker else ""
    if "editable" in entry:
        uri = file_uri(entry["editable"])
        return None if uri is None or extra or tail else "-e " + uri
    if "git" in entry:
        parts = urlsplit(str(entry["git"]))
        query = dict(parse_qsl(parts.query))
        if set(query) - {"rev", "tag", "branch", "subdirectory"}:
            return None
        ref = query.get("rev") or query.get("tag") or query.get("branch")
        line = name + extra + " @ git+" + urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        line += "@" + ref if ref else ""
        line += "#subdirectory=" + query["subdirectory"] if query.get("subdirectory") else ""
    elif "directory" in entry or "path" in entry:
        uri = file_uri(entry.get("directory") or entry.get("path"))
        if uri is None:
            return None
        line = name + extra + " @ " + uri
    elif "url" in entry:
        line = name + extra + " @ " + str(entry["url"])
    elif set(entry) <= {"name", "extras", "marker", "specifier"}:
        line = name + extra + str(entry.get("specifier") or "")
    else:
        return None
    return line + tail


def from_dist(dist, pins, env_dir, extra=""):
    """An installed extension -> (line, reinstall command) or (None, why none can be given).
    ``extra``: the ``[extras]`` the receipt asked for it with, which the command keeps."""
    name, version = dist.metadata["Name"], dist.version
    raw = dist.read_text("direct_url.json")
    if not raw:
        line = name + "==" + version
        return line, "aelix extension install " + quote(name + extra + "==" + version) + INDEX_NOTE
    info = json.loads(raw)
    url = str(info["url"])
    sub = info.get("subdirectory")
    sub_part = "#subdirectory=" + sub if sub else ""
    if "vcs_info" in info:
        vcs = info["vcs_info"]
        commit = str(vcs.get("commit_id") or "")
        if vcs.get("vcs") != "git" or not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", commit):
            return None, ("it came from a " + str(vcs.get("vcs")) + " checkout this installer cannot pin,"
                          " so there is no command to reinstall it from here")
        source = "git+" + url + "@" + commit + sub_part
        return name + " @ " + source, "aelix extension install " + quote(
            name + extra + " @ " + source if extra else source)
    path = url_path(url)
    if path is None:
        line = name + " @ " + url
        return line, uv_pip(env_dir, name + extra + " @ " + url)
    uri = file_uri(path)
    if "dir_info" in info:
        if not os.path.isdir(path) or uri is None:
            return None, ("its source directory " + path + " is gone or has a '#' in it, so there is no"
                          " command to reinstall it from here")
        if info["dir_info"].get("editable"):
            line = "-e " + uri
            return line, uv_pip(env_dir, line)
        return name + " @ " + uri + sub_part, "aelix extension install " + quote(path + extra)
    if os.path.isfile(path) and uri is not None:
        return name + " @ " + uri, "aelix extension install " + quote(path + extra)
    # `aelix extension install <file>` installs a staged copy whose directory is gone
    # by now; the pin it recorded names the original file and its hash (ADR-0187).
    for identity, digest in pins.get(os.path.basename(path), []):
        try:
            original = file_uri(identity)
            if original is not None and os.path.isfile(identity) and sha256_of(identity) == digest:
                return name + " @ " + original, "aelix extension install " + quote(identity + extra)
        except OSError:
            continue
    return None, ("the file it was installed from is gone (" + os.path.basename(path) + "), so there is"
                  " no command to reinstall it from here")


def files_of(dist):
    """What each file the RECORD lists holds now, by sha256 of its bytes (not RECORD's claim)."""
    out = {}
    try:
        listed = list(dist.files or ())
    except Exception:  # a RECORD importlib cannot parse lists nothing to compare
        return out
    for item in listed:
        try:
            rel = str(item).replace("\\", "/")
            if rel.startswith("../") or ".dist-info/" in rel or rel.endswith(".pyc") or "__pycache__/" in rel:
                continue
            digest = hashlib.sha256(item.locate().read_bytes()).digest()
            out[rel] = "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        except Exception:  # not on disk (3.11 lists these, 3.12+ drops them) or unreadable
            continue
    return out


def requirement_key(line):
    """A Requires-Dist line in one spelling: build tools differ in spaces, quotes,
    `name (spec)` against `namespec`, and the order of a specifier's parts."""
    text = re.sub(r"\s+", "", str(line)).replace('"', "'")
    head, _, marker = text.partition(";")
    m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\(?([^\x29]*)\)?$", head)  # \x29: a closing parenthesis
    if not m:
        return text.lower()
    extras = ",".join(sorted(canon(x) for x in (m.group(2) or "[]")[1:-1].split(",") if x))
    spec = ",".join(sorted(x for x in m.group(3).split(",") if x))
    return canon(m.group(1)) + "[" + extras + "]" + spec + ";" + marker.lower()


def meta_of(dist):
    """What the dist-info says beside its files: its entry points, and what it pulls in
    (Requires-Dist) and offers (Provides-Extra). A wheel that keeps the files and drops
    its entry points, or adds a dependency, is not the extension that was installed."""
    try:
        points = sorted(ep.group + " " + ep.name + "=" + re.sub(r"\s+", "", ep.value)
                        for ep in dist.entry_points)
    except Exception:  # an entry_points.txt importlib cannot parse: its text, as it is
        try:
            points = ["text " + str(dist.read_text("entry_points.txt"))]
        except Exception:
            points = ["unreadable"]
    try:
        meta = dist.metadata
        requires = sorted(requirement_key(r) for r in (meta.get_all("Requires-Dist") or []))
        extras = sorted(canon(e) for e in (meta.get_all("Provides-Extra") or []))
    except Exception:
        requires, extras = ["unreadable"], ["unreadable"]
    return {"entry_points": points, "requires": requires, "extras": extras}


def installed_dists(unread=None):
    """Each distribution by canonical name. One whose METADATA names nothing readable goes
    to ``unread`` when it is given: it can still be named from its directory."""
    out = {}
    try:
        for dist in importlib.metadata.distributions():
            try:  # get_all: a missing METADATA reads as empty, and ["Name"] warns (3.12+)
                names = dist.metadata.get_all("Name") or []
                name = names[0] if names else None
            except Exception:
                name = None
            if name:
                out.setdefault(canon(name), dist)
            elif unread is not None:
                unread.append(dist)
    except Exception as exc:  # a directory importlib cannot walk: what it found so far
        say("could not read every distribution of the environment (" + type(exc).__name__ + "), so"
            " one it did not reach is not carried and not named here")
    return out


def asked_extra(entry):
    """The ``[extras]`` the receipt asked for an extension with, or "" (none, or unreadable)."""
    extras = entry.get("extras") if isinstance(entry, dict) else None
    if isinstance(extras, list) and extras and all(isinstance(x, str) for x in extras):
        return "[" + ",".join(extras) + "]"
    return ""


def asked_for(name, line, entry):
    """``line`` with the extras and marker the receipt asked for this extension with, and
    a note when they cannot go with it."""
    if not isinstance(entry, dict):
        return line, ""
    extras = entry.get("extras") or []
    marker = entry.get("marker") or ""
    if (not isinstance(extras, list) or not all(isinstance(x, str) for x in extras)
            or not isinstance(marker, str)):
        return line, " (its uv receipt asks for extras or a marker this installer cannot read back;" \
            " carried without them)"
    if not extras and not marker:
        return line, ""
    if line.startswith("-e ") or not line.startswith(name):
        return line, " (an editable line cannot carry the receipt's extras " + ",".join(extras) \
            + "; carried without them)"
    extra = "[" + ",".join(extras) + "]" if extras else ""
    return name + extra + line[len(name):] + (" ; " + marker if marker else ""), ""


def write_lines(path, lines):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(line + "\n" for line in lines))


def read_receipt(env_dir):
    try:
        import tomllib

        with open(os.path.join(env_dir, "uv-receipt.toml"), "rb") as fh:
            requirements = tomllib.load(fh)["tool"]["requirements"]
        if not isinstance(requirements, list):
            raise TypeError("requirements")
        return requirements
    except Exception as exc:
        say("could not read the uv receipt of the current aelix (" + type(exc).__name__ + "), so what it"
            " adds besides the extensions is not carried")
        return []


def bad(line):
    return any(ch in line for ch in "\r\n\x00")


def collect(env_dir, state):
    unread = []
    installed = installed_dists(unread)
    unread_names = {canon(stem_of(dist).split("-", 1)[0]) for dist in unread}
    items, derived, asked = [], {}, {}
    for entry in read_receipt(env_dir):
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name or bad(name):
            say("not carried: a uv receipt entry this installer cannot read, so there is no command to"
                " reinstall it from here")
            continue
        if canon(name) == "aelix":
            continue
        dist = installed.get(canon(name))
        if dist is None and canon(name) in unread_names:
            continue  # installed, with a METADATA that cannot be read: named below
        if dist is None:
            say("not carried: " + name + " - the uv receipt names it, but it is not installed now, so there"
                " is nothing to reinstall")
            continue
        if is_extension(dist):
            asked[canon(name)] = entry  # carried below, from what is installed now
            continue
        try:
            line = from_receipt(entry)
        except Exception:
            line = None
        if line is None or bad(line):
            say("not carried: " + name + " - uv recorded it in a form this installer cannot read back, so"
                " there is no command to reinstall it from here")
            continue
        items.append((line, "not carried: " + line + " - reinstall it with: " + uv_pip(env_dir, line),
                      "not carried: " + line + FAILED + NO_COMMAND))
        say("carrying " + line + " (already in the uv receipt)")
    pins = path_pins()
    for key, dist in sorted(installed.items()):
        if key in FIRST_PARTY or not is_extension(dist):
            continue
        label = key
        try:
            name = str(dist.metadata["Name"])
            label = name + " " + str(dist.version)
            line, how = from_dist(dist, pins, env_dir, asked_extra(asked.get(key)))
            note = ""
            if line is not None:
                line, note = asked_for(name, line, asked.get(key))
        except Exception as exc:
            say("not carried: " + label + " - " + unreadable(exc))
            continue
        if line is None or bad(line):
            say("not carried: " + label + " - " + (how if line is None else "its source has a control"
                " character, so there is no command to reinstall it from here"))
            continue
        files = files_of(dist)
        if not files:
            say("not carried: " + label + " - it records no installed files to compare; reinstall it with: "
                + how)
            continue
        derived[line] = {"key": key, "label": label, "files": files, "meta": meta_of(dist),
                         "restore": how}
        # A name==version may come from an index the installer's uv does not use; the
        # same source again (a git commit, a file) fails the same way.
        index = "==" in line and " @ " not in line and not line.startswith("-e ")
        failed = FAILED + ("; from an index this installer does not use, reinstall it with: " + how
                           if index else NO_COMMAND)
        items.append((line, "not carried: " + label + " - reinstall it with: " + how,
                      "not carried: " + label + failed))
        say("carrying " + label + " as " + line + note)
    for dist in unread:
        stem = stem_of(dist)
        if not is_extension(dist) or canon(stem.split("-", 1)[0]) in FIRST_PARTY:
            continue
        try:
            points = ", ".join(sorted(ep.name for ep in dist.entry_points if ep.group == GROUP))
        except Exception:
            points = "unreadable"
        shown = stem.replace("-", " ", 1) if stem else "an extension"
        say("not carried: " + shown + " - its METADATA cannot be read, so this installer knows it only by"
            " its directory (" + stem + ".dist-info) and its entry points (" + points + "), and there is"
            " no command to reinstall it from here")
    write_lines(os.path.join(state, "with.txt"), [item[0] for item in items])
    write_lines(os.path.join(state, "restore.txt"), ["aelix-install: " + item[1] for item in items])
    write_lines(os.path.join(state, "failed.txt"), ["aelix-install: " + item[2] for item in items])
    with open(os.path.join(state, "expect.json"), "w", encoding="utf-8") as fh:
        json.dump(derived, fh)
    return 0


def check(state, taken):
    with open(os.path.join(state, "expect.json"), encoding="utf-8") as fh:
        expected = json.load(fh)
    with open(taken, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    installed = installed_dists()
    kept, labels, out = [], [], 0
    for line in lines:
        item = expected.get(line)
        if item is None:
            kept.append(line)  # a receipt requirement: carried as uv recorded it
            continue
        dist = installed.get(item["key"])
        if dist is None:
            why = "it is missing from"
        elif files_of(dist) != item["files"]:
            why = "its files differ in"
        elif meta_of(dist) != item["meta"]:
            why = "its entry points or what it depends on (Requires-Dist, Provides-Extra) differ in"
        else:
            kept.append(line)
            labels.append(item["label"])
            continue
        say("not carried: " + item["label"] + " - " + why + " the new environment, so it is taken out"
            + "; reinstall it with: " + item["restore"])
        out = 3
    write_lines(os.path.join(state, "kept.txt"), kept)
    write_lines(os.path.join(state, "extensions.txt"), labels)
    return out


def final(state, carried):
    """After the last install (#936): an extension `collect` read that is in the new
    environment although it was not carried came back because something installed
    requires it (the release, another extension, a receipt requirement), and each one
    is named, with whether it is what was installed before. present.txt lists every
    extension the new environment has: they, not what was carried, decide whether
    `aelix extension verify` runs."""
    try:
        with open(os.path.join(state, "expect.json"), encoding="utf-8") as fh:
            expected = json.load(fh)
    except FileNotFoundError:  # nothing was collected: a first install, or none to read
        expected = {}
    with open(carried, encoding="utf-8") as fh:
        lines = set(fh.read().splitlines())
    # The carried lines are collect's own, one per name (kept.txt): the one carried
    # is skipped by its name's key, so the new environment's spelling of it does not
    # matter (Codex round 1).
    stayed = {item["key"] for line, item in expected.items() if line in lines}
    installed = installed_dists()
    for item in sorted(expected.values(), key=lambda it: it["key"]):
        dist = installed.get(item["key"])
        if item["key"] in stayed or dist is None:
            continue
        try:
            now = str(dist.metadata["Name"]) + " " + str(dist.version)
            same = str(dist.version) == item["label"].rsplit(" ", 1)[-1]
        except Exception:
            now, same = item["label"].rsplit(" ", 1)[0], False
        if same and files_of(dist) == item["files"] and meta_of(dist) == item["meta"]:
            say(now + " is in the new environment after all: something installed requires it, and"
                " its files are the ones installed before")
        else:
            say(now + " is in the new environment although " + item["label"] + " was not carried:"
                " something installed requires it, and it is not what was installed before (its"
                " version, files, entry points or what it depends on differ)")
    # Every distribution, not one per name: two of one name both count (Codex round 1).
    # A walk that breaks lists nothing, so the verify runs on all of them.
    present = []
    for dist in importlib.metadata.distributions():
        if not is_extension(dist):
            continue
        try:
            names = dist.metadata.get_all("Name") or []
            label = str(names[0]) + " " + str(dist.version) if names else None
            first = canon(names[0]) if names else None
        except Exception:
            label = first = None
        if label is None:
            stem = stem_of(dist)
            first = canon(stem.split("-", 1)[0])
            label = stem.replace("-", " ", 1) if stem else "an extension"
        if first not in FIRST_PARTY and label not in present:
            present.append(label)
    write_lines(os.path.join(state, "present.txt"), sorted(present))
    return 0


def main(argv):
    try:
        # A name the console cannot encode prints escaped (a cp1252 console on Windows).
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
        if len(argv) == 4 and argv[1] == "collect":
            return collect(argv[2], argv[3])
        if len(argv) == 4 and argv[1] == "check":
            return check(argv[2], argv[3])
        if len(argv) == 4 and argv[1] == "final":
            return final(argv[2], argv[3])
    except Exception as exc:
        say("carry.py " + argv[1] + " stopped: " + type(exc).__name__ + ": " + str(exc)[:200])
        return 1
    print("usage: collect <tool env dir> <state dir> | check <state dir> <requirements file>"
          " | final <state dir> <carried requirements file>")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
AELIX_CARRY_PY
# names_in_files <env dir>: the extensions an environment's own files name, for when
# its python cannot read them (aelix's own distributions left out): the project name
# and version its METADATA gives, else the dist-info directory's, said to be that.
names_in_files() {
  for _ep in "$1"/lib/python*/site-packages/*.dist-info/entry_points.txt; do
    if [ ! -f "$_ep" ] || ! grep -q '^\[aelix\.extensions\]' "$_ep"; then continue; fi
    _i="${_ep%/entry_points.txt}"; _d="${_i##*/}"; _d="${_d%.dist-info}"
    case "$_d" in aelix-*|aelix_ai-*|aelix_agent_core-*|aelix_coding_agent-*|aelix_server-*) continue ;; esac
    _nm="$(sed -n 's/^Name:[[:space:]]*//p' "$_i/METADATA" 2>/dev/null | head -n 1 | tr -d '\r')"
    _vn="$(sed -n 's/^Version:[[:space:]]*//p' "$_i/METADATA" 2>/dev/null | head -n 1 | tr -d '\r')"
    if [ -n "$_nm" ]; then
      printf '%s %s\n' "$_nm" "$_vn"
    else
      printf '%s %s (named from its directory: its METADATA cannot be read)\n' "${_d%%-*}" "${_d#*-}"
    fi
  done
}
# not_carried <requirements file>: the line naming each requirement in it as not carried.
not_carried() {
  while IFS= read -r _l; do
    _k="$(grep -n -F -x -e "$_l" "$carry/with.txt" | head -n 1 | cut -d: -f1)"
    if [ -n "$_k" ]; then sed -n "${_k}p" "$carry/restore.txt"; fi
  done < "$1"
}
# failed_line <n>: why requirement n is left out after uv could not install it with
# this release (failed.txt, line n, with the release's version put in), on a line of
# its own after uv's. Its command, where there is one, is one that can work: not the
# same source again.
failed_line() {
  after_uv
  sed -n "${1}p" "$carry/failed.txt" | sed "s|@VERSION@|$version|"
}
# after_uv: what is printed after a failed uv call starts on a line of its own; uv's
# last message may not end its line (its build-failure hint does not, uv 0.11.19).
after_uv() { printf '\n' >&2; }
# add_back: aelix is installed alone; add the carried requirements one at a time on
# top of the ones that went in, and name each one uv cannot install with this release.
# A failed build removes the environment (uv 0.11.19 and 0.13.10), so when the last
# try failed, what went in is installed again.
add_back() {
  : > "$carry/in.txt"
  _n="$(wc -l < "$carry/with.txt" | tr -d ' ')"
  if [ "$_n" -eq 1 ]; then failed_line 1; return 0; fi
  _i=0
  _last=ok
  while [ "$_i" -lt "$_n" ]; do
    _i=$((_i + 1))
    { cat "$carry/in.txt"; sed -n "${_i}p" "$carry/with.txt"; } > "$carry/try.txt"
    if install_aelix --with-requirements "$carry/try.txt"; then
      mv "$carry/try.txt" "$carry/in.txt"
      _last=ok
    else
      failed_line "$_i"
      _last=failed
    fi
  done
  if [ "$_last" = ok ]; then return 0; fi
  if [ -s "$carry/in.txt" ] && install_aelix --with-requirements "$carry/in.txt"; then return 0; fi
  install_aelix || die_install
  not_carried "$carry/in.txt"
  : > "$carry/in.txt"
}
carried=""
: > "$carry/unread.txt"
if [ -n "$cur_env" ]; then
  # A command printed for one left out names uv's tool path when it leads to this
  # environment: after the switch it leads to the new one, and this directory goes.
  shown="$cur_env"
  if [ -L "$tool_link" ] && [ "$(physical "$tool_link")" = "$cur_env" ]; then shown="$tool_link"; fi
  log "reading what the current aelix environment holds ($cur_env)..."
  if ! "$cur_env/bin/python" -I -c pass >/dev/null 2>&1 </dev/null; then
    log "the current aelix environment's python does not run, so nothing in it can be carried over."
    names_in_files "$cur_env" > "$carry/unread.txt"
  elif "$cur_env/bin/python" -I "$tmp/carry.py" collect "$shown" "$carry" </dev/null; then
    if [ -s "$carry/with.txt" ]; then carried=yes; fi
  else
    log "could not read the current aelix environment; nothing in it is carried over."
    names_in_files "$cur_env" > "$carry/unread.txt"
  fi
fi
if [ -z "$carried" ]; then
  install_aelix || die_install
else
  cp "$carry/with.txt" "$carry/in.txt"
  if ! install_aelix --with-requirements "$carry/in.txt"; then
    after_uv
    log "the install with the carried requirements failed; installing aelix alone, then adding them back one at a time."
    install_aelix || die_install
    add_back
  fi
  if [ -s "$carry/in.txt" ]; then
    _check=0
    "$new_env/bin/python" -I "$tmp/carry.py" check "$carry" "$carry/in.txt" </dev/null || _check=$?
    if [ "$_check" -eq 3 ]; then
      log "reinstalling without what was taken out..."
      if [ ! -s "$carry/kept.txt" ]; then
        install_aelix || die_install
        carried=""
      elif ! install_aelix --with-requirements "$carry/kept.txt"; then
        after_uv
        log "that reinstall failed; installing aelix with nothing carried over."
        install_aelix || die_install
        not_carried "$carry/kept.txt"
        carried=""
      fi
    elif [ "$_check" -ne 0 ]; then
      log "could not compare the carried extensions (exit $_check); installing aelix with nothing carried over."
      install_aelix || die_install
      not_carried "$carry/in.txt"
      carried=""
    fi
  else
    carried=""
  fi
fi

# The switch (#934). Only an environment whose own entry point exits 0 and prints the
# version it was built for on stdout takes over; up to here nothing the current aelix
# runs from changed.
_rc=0
_got="$("$new_env/bin/aelix" --version 2>"$tmp/version.err" </dev/null)" || _rc=$?
if [ "$_rc" -ne 0 ] || [ "$_got" != "$version" ]; then
  _why="printed '$_got'"
  if [ "$_rc" -ne 0 ]; then _why="exited $_rc (stdout '$_got')"; fi
  if [ -s "$tmp/version.err" ]; then _why="$_why, and on stderr '$(head -c 300 "$tmp/version.err" | tr '\n' ' ' | sed 's/ *$//')'"; fi
  die "the new aelix in $new_env $_why for --version, not $version, so aelix was not switched to it. $(unchanged)"
fi
if ! owns_lock; then
  die "another aelix install took over the install lock (pid $(cat "$lock_held/pid" 2>/dev/null || echo unknown)) while this one built, so this one did not switch aelix. $(unchanged)"
fi
# A directory in the launcher's place, or a link to one, takes the switch's link inside
# it: `mv -f` onto a directory moves into it, BSD and GNU alike, and exits 0, so the
# install went on: uv's tool path moved to the new version, gc deleted the version
# before, and the line exited 0 with no launcher (#939). The installed aelix is as it
# was, so the line stops here.
if [ -d "$bin_dir/aelix" ]; then
  die "$bin_dir/aelix is a directory (or a link to one), so the aelix launcher cannot go there; move it out of the way and run this line again. $(unchanged)"
fi
# The sessions of the version before, each pid once: a session of an install before
# #934 names its directory as uv wrote the path, which differs from cur_env's physical
# form when a part of uv's tool path is a symlink (macOS's /tmp, a symlinked HOME;
# #934 review round 2). Only that real directory: a session started through the
# symlink of this layout is not one gc keeps (ADR-0322's known limits), so it is not
# counted as one that keeps its version (review round 3).
_open=""
if [ -n "$cur_env" ]; then
  _open="$({ holders "$cur_env" || true; if [ ! -L "$tool_link" ] && [ "$(physical "$tool_link")" = "$cur_env" ]; then holders "$tool_link" || true; fi; } | awk '!seen[$1]++')"
fi
mkdir -p "$bin_dir" || die "cannot create $bin_dir. $(unchanged)"
rm -f "$bin_dir/.aelix-switch-$$"
switching=yes
if ! { ln -s "$new_env/bin/aelix" "$bin_dir/.aelix-switch-$$" && mv -f "$bin_dir/.aelix-switch-$$" "$bin_dir/aelix"; }; then
  rm -f "$bin_dir/.aelix-switch-$$"
  die "could not point $bin_dir/aelix at $new_env/bin/aelix. $(unchanged)"
fi
# The new launcher is a link to a file. A directory made in its place after the check
# above took the link inside it (#939, Codex round 1): the launcher is what it was, so
# the link comes out and the line stops as there.
if [ -d "$bin_dir/aelix" ]; then
  rm -f "$bin_dir/aelix/.aelix-switch-$$"
  die "$bin_dir/aelix is a directory (or a link to one), so the aelix launcher cannot go there; move it out of the way and run this line again. $(unchanged)"
fi
switched=yes
# uv's tool path follows. When it cannot (its directory is read-only, or a file), it
# keeps leading to the version before, which `gc` then keeps (`protected`) until an
# install can move it. `uv tool list` names no tool whose directory is a link (ADR-0322
# M11), so on this layout it names aelix only while uv's tool path is the real
# directory of an install before #934; the lines below say what the path leads to.
# `ln -sfn`, not `ln -s` + `mv -f`: mv onto a symlink to a directory moves into that
# directory (BSD and GNU alike, ADR-0322). Nothing runs through this link.
if ! mkdir -p "$tool_dir" 2>/dev/null; then
  log "could not create $tool_dir, so $tool_link does not lead to aelix $version until an install that can."
elif [ -L "$tool_link" ] || [ ! -e "$tool_link" ]; then
  ln -sfn "$new_env" "$tool_link" \
    || log "could not point $tool_link at $new_env; it leads to the version before this one, which is kept, until an install that can."
elif [ -d "$tool_link" ]; then
  if _legacy="$(holders "$tool_link")" && [ -z "$_legacy" ]; then
    _parked="$park_root/.aelix-legacy-$(date +%s)-$$"
    if mv "$tool_link" "$_parked"; then
      ln -s "$new_env" "$tool_link" \
        || log "could not point $tool_link at $new_env; it leads nowhere until the next install."
    else
      log "could not move the aelix installed before #934 out of $tool_link; 'uv tool list' names it until the next install."
    fi
  else
    log "the aelix installed in $tool_link before this layout still runs, so it stays there until an install after its sessions end; 'uv tool list' names it until then."
  fi
fi
gc "$new_name"
if [ -n "$_open" ]; then
  log "aelix $version is installed. $(printf '%s\n' "$_open" | wc -l | tr -d ' ') open aelix process(es) keep running ${cur_version:-the version before} until you restart them."
fi

if [ -s "$carry/unread.txt" ]; then
  while IFS= read -r _x; do
    log "not carried: $_x - the current environment could not be read"
  done < "$carry/unread.txt"
  if "$new_env/bin/aelix" extension restore --help >/dev/null 2>&1 </dev/null; then
    log "'aelix extension restore --all' puts back each one 'aelix extension install' recorded at a pin; the next interactive aelix start does it too."
  else
    log "aelix $version has no restore command: reinstall each with 'aelix extension install <the git URL, path or name you installed it from>'."
  fi
fi

# The carried extensions are what was installed before, but no aelix pin check ran
# on them here (ADR-0321): the new aelix's own import-free verdict says whether each
# binds on this release. Its verdict is printed and the update is kept either way.
# What the new environment holds decides whether it runs, not what was carried
# (#936): an extension `check` took out, or one left out when an install failed,
# comes back when something installed requires it (the release, another extension,
# a receipt requirement). `final` names each one that did and lists every extension
# there; when it cannot, the verify runs anyway. Nothing here stops an install that
# has switched (Codex round 1: a kept.txt gone before the copy exited 1).
_final=0
if [ -n "$carried" ]; then
  cp "$carry/kept.txt" "$carry/final-carried.txt" 2>/dev/null || _final=1
else
  (: > "$carry/final-carried.txt") 2>/dev/null || _final=1
fi
if [ "$_final" -eq 0 ]; then
  "$new_env/bin/python" -I "$tmp/carry.py" final "$carry" "$carry/final-carried.txt" </dev/null || _final=$?
fi
_present=""
if [ "$_final" -eq 0 ] && [ -f "$carry/present.txt" ]; then
  _present="$(cat "$carry/present.txt" 2>/dev/null)" || _final=1
fi
_verify_all="every carried extension"
if [ -n "$carried" ] && [ -s "$carry/extensions.txt" ]; then
  log "carried over: $(tr '\n' ',' < "$carry/extensions.txt" | sed 's/,$//; s/,/, /g'). Checking them with the new aelix:"
  # The verify takes every extension there: one there that was not carried, or a
  # list that could not be made, and the verdict is not about the carried ones only.
  if [ "$_final" -ne 0 ]; then
    _verify_all="every extension in the new environment"
  elif [ -n "$_present" ] && printf '%s\n' "$_present" | grep -q -v -x -F -f "$carry/extensions.txt"; then
    _verify_all="every extension in the new environment"
  fi
elif [ "$_final" -ne 0 ]; then
  log "could not list the extensions in the new environment (exit $_final). Checking them with the new aelix:"
  _verify_all="every extension in the new environment"
elif [ -n "$_present" ]; then
  log "the new environment has extensions this install did not carry over: $(printf '%s\n' "$_present" | tr '\n' ',' | sed 's/,$//; s/,/, /g'). Checking them with the new aelix:"
  _verify_all="every extension in the new environment"
else
  _verify_all=""
fi
if [ -n "$_verify_all" ]; then
  _verify=0
  "$new_env/bin/aelix" extension verify </dev/null || _verify=$?
  case "$_verify" in
    0) log "$_verify_all binds on aelix $version." ;;
    1) log "an extension above does not bind on aelix $version. The update is kept, and aelix leaves out what does not bind; 'aelix extension remove <name>' removes one." ;;
    *) log "'aelix extension verify' exited $_verify; run it again after the install to see each extension's verdict." ;;
  esac
fi

# ── Step 6: post-install smoke + PATH hint ──────────────────────────────────
# The smoke runs the launcher this install switched (through `command`, so no
# shell function of that name stands in for it), not the first `aelix` this shell
# finds. With an activated virtual environment, a pip or pipx install, or an older
# copy in a directory ahead of uv's tool bin, the line printed that one's version,
# then "done. 'aelix' is on your PATH.", and 'aelix' in this shell kept starting it
# (#937). What `aelix` resolves to is compared with the launcher as a file, with
# `test -ef` (the same device and inode once links are followed; POSIX.1-2024, and
# dash, bash, ksh and busybox had it before): a PATH entry that reaches uv's tool
# bin through a symlink or spells it in another case, or another link to the
# launcher, starts what the launcher starts. A lookup with no slash in it is the
# shell's own function or alias, except that dash and busybox name a file in the
# current directory that an empty PATH entry reaches with no slash too (a '.'
# entry gives './aelix' in every shell measured). `type` tells that file from a
# function, which bash imports when one is exported, so a function is not taken
# for a file beside it.
# The activated environment is the one whose bin (Scripts under Git Bash) is the
# directory `aelix` was found in: that is the PATH entry `deactivate` takes away.
command "$bin_dir/aelix" --version </dev/null || log "installed, but '$bin_dir/aelix --version' returned non-zero."
_first="$(command -v aelix 2>/dev/null || true)"
case "$_first" in
  ""|*/*) ;;
  *)
    case ":$PATH:" in
      *::*)
        case "$(type aelix 2>/dev/null || true)" in
          *" is a function"*|*" is a shell function"*) ;;
          *) if [ -f "$_first" ]; then _first="./$_first"; fi ;;
        esac
        ;;
    esac
    ;;
esac
case "$_first" in
  */*)
    if [ "$_first" -ef "$bin_dir/aelix" ]; then
      log "done. 'aelix' is on your PATH."
    else
      _first_dir="$(dirname -- "$_first")"
      log "installed, but this shell finds another aelix first on its PATH: $_first. 'aelix' here starts that one, not the launcher in $bin_dir."
      if [ -n "${VIRTUAL_ENV-}" ] && { [ "$_first_dir" -ef "$VIRTUAL_ENV/bin" ] || [ "$_first_dir" -ef "$VIRTUAL_ENV/Scripts" ]; }; then
        log "it is in the active virtual environment ($VIRTUAL_ENV): run 'deactivate', or start $bin_dir/aelix."
      else
        log "remove it, or put $bin_dir ahead of $_first_dir in PATH; until then, start $bin_dir/aelix."
      fi
    fi
    ;;
  ?*)
    log "installed, but 'aelix' in this shell is the shell's own '$_first' (a function or an alias), not the launcher in $bin_dir: remove it, or start $bin_dir/aelix."
    ;;
  *)
    # The launcher landed in uv's tool bin but this shell cannot see it. Until
    # beta.2 this branch only ADVISED running `uv tool update-shell`, which left
    # the one step that decides whether `aelix` works in the next terminal to
    # the user. Run it here instead — it appends the tool bin to the shell's rc
    # file, idempotently, and prints what it changed — and say which shell to
    # reopen. It cannot fix THIS shell's PATH, hence the log line.
    log "installed. The 'aelix' launcher is in uv's tool bin (usually ~/.local/bin), which is not on this shell's PATH."
    if uv tool update-shell; then
      log "PATH updated for future shells. Open a new terminal (or 'source' your shell rc) and run: aelix --version"
    else
      log "'uv tool update-shell' failed; add uv's tool bin to PATH by hand (\`uv tool dir --bin\`) and re-run: aelix --version"
    fi
    ;;
esac
# The script's last line: the EXIT trap keeps a 0 status only from here on (#461).
finished=yes
