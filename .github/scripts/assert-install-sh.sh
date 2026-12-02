#!/bin/sh
# Post-conditions for install.sh (#279), asserted from a SEPARATE step so the
# install step stays the documented one-liner and nothing else.
#
# The model is .github/scripts/assert-install-ps1.ps1 (#106, #263); assertions
# (1)-(4) are its four, ported. Scope discipline is the same: only what
# install.sh itself promises. It does not promise that aelix runs a turn, that
# the TUI draws, or that a NEW login shell finds `aelix` -- Step 6 hands that to
# `uv tool update-shell`, and only the next terminal can see it.
#
# POSIX sh on purpose, run as `sh <this file>`: on ubuntu-latest that is dash,
# on macos-latest it is bash 3.2 in POSIX mode -- the two `sh` dialects the
# README's `| sh` reaches.
#
# Knobs (environment), set by each step of the install-sh-e2e job:
#   E2E_ARM              which install pass this is, named in every failure.
#   E2E_EXPECT_EXTRAS    the extras the pass asked for. Default `tui` (install.sh
#                        Step 0's default); set-but-empty means the bare CLI.
#   E2E_EXPECT_TAG       the release tag the pass pinned with AELIX_VERSION
#                        (#278). Unset means the newest release, resolved
#                        through `gh api` as install.sh's Step 3 resolves it.
#   E2E_EXPECT_PYTHON    the interpreter request the pass made. Empty or unset
#                        means install.sh's default FOR THE RELEASE INSTALLED
#                        (INSTALLER_PY_SUPPORTED or INSTALLER_PY_BEFORE_B3
#                        below), and then the interpreter must be inside that
#                        range. A bare minor such as `3.11` means exactly that
#                        minor.
#   E2E_EXPECT_EXTENSION a distribution with an `aelix.extensions` entry point the
#                        job installed with `aelix extension install` BEFORE this
#                        pass (#926, ADR-0321): this pass's install.sh must have
#                        carried it over - still discovered, and in the receipt.
#   E2E_EXPECT_UPGRADE_KEEPS  with E2E_EXPECT_EXTENSION, also run `uv tool upgrade
#                        aelix` and assert the extension is still there after it.
#   E2E_EXPECT_LEGACY_HELD  set when a session of an install made before #934
#                        ran during this pass: uv's tool path is then still that
#                        install's real directory (ADR-0322), not a symlink.
#   E2E_STATE_DIR        where the "an install ran since the last assert"
#                        marker lives. Default $RUNNER_TEMP, else $TMPDIR, else /tmp.
#   GH_TOKEN             for `gh api` (the expected version is resolved through
#                        it, independently of install.sh's own grep/sed).

set -eu

# The two ranges install.sh Step 5 chooses its default between, by the release
# it installs (#278, ADR-0265). 0.1.0 and later pin openai>=2.7.2 and run on
# 3.14; the two releases published before #278, v0.1.0-beta.1 and
# v0.1.0-beta.2, pin openai<2.0, which dies mid-turn on 3.14 (#262), and keep
# the older range. This script NAMES those two releases below instead of
# comparing versions the way install.sh does, so a wrong comparison there
# surfaces as a disagreement here rather than as two copies of one bug.
# tests/packaging_gate/test_install_ps1_parity.py holds both values equal to
# install.sh's, as it does for assert-install-ps1.ps1.
INSTALLER_PY_SUPPORTED='>=3.11,<3.15'
INSTALLER_PY_BEFORE_B3='>=3.11,<3.14'

ARM="${E2E_ARM:-unnamed pass}"
EXPECT_TAG="${E2E_EXPECT_TAG:-}"
EXPECT_EXTRAS="${E2E_EXPECT_EXTRAS-tui}"
EXPECT_PYTHON="${E2E_EXPECT_PYTHON:-}"
EXPECT_EXTENSION="${E2E_EXPECT_EXTENSION:-}"
EXPECT_UPGRADE_KEEPS="${E2E_EXPECT_UPGRADE_KEEPS:-}"
EXPECT_LEGACY_HELD="${E2E_EXPECT_LEGACY_HELD:-}"
STATE_DIR="${E2E_STATE_DIR:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}}"

# Every failure names the pass and the post-condition, so a red run says which
# arm failed and why without opening the log of the install step.
fail() {
  printf '::error::install.sh e2e [%s] post-condition %s: %s\n' "$ARM" "$1" "$2"
  exit 1
}
ok() { printf 'install.sh e2e [%s] %s\n' "$ARM" "$*"; }

# canon <path>: the directory part with every symlink resolved (macOS /tmp is
# /private/tmp; the Astral installer writes `$XDG_DATA_HOME/../bin` to
# GITHUB_PATH verbatim), the last component kept as is. The tool launcher is
# itself a symlink into the tool environment, so resolving the last component
# would make ANY link to that environment look like the launcher.
canon() {
  _d="$(cd "$(dirname "$1")" 2>/dev/null && pwd -P)" || return 1
  printf '%s/%s\n' "$_d" "$(basename "$1")"
}

for _tool in uv gh curl; do
  command -v "$_tool" >/dev/null 2>&1 \
    || fail 0 "'$_tool' is not on PATH in this step (PATH=$PATH)."
done

tool_dir="$(uv tool dir)" || fail 0 "'uv tool dir' failed."
bin_dir="$(uv tool dir --bin)" || fail 0 "'uv tool dir --bin' failed."
vroot="${XDG_DATA_HOME:-$HOME/.local/share}/aelix/versions"

# -- (L) The layout #934 promises (ADR-0322) ----------------------------------
# install.sh builds each release in a directory of its own under $vroot and
# switches by pointing the launcher in uv's tool bin straight at that
# environment's own script, so a session runs from the real path of its
# version. uv's tool path is a symlink to the same environment; nothing runs
# through it. The environment every check below reads is the one the launcher
# runs, found from the launcher itself.
[ -e "$bin_dir/aelix" ] || [ -L "$bin_dir/aelix" ] \
  || fail 1 "no launcher at '$bin_dir/aelix' (uv tool bin = '$bin_dir'). install.sh Step 6 promises it lands in uv's tool bin."
launcher_target="$(readlink "$bin_dir/aelix" 2>/dev/null)" \
  || fail L "'$bin_dir/aelix' is not a symlink; install.sh points it into $vroot (#934)."
case "$launcher_target" in
  "$vroot"/*/aelix/bin/aelix) ;;
  *) fail L "'$bin_dir/aelix' points at '$launcher_target', not into a version directory under '$vroot' (#934)." ;;
esac
env_dir="${launcher_target%/bin/aelix}"
if [ -n "$EXPECT_LEGACY_HELD" ]; then
  # A session of the install before #934 ran from uv's tool path during this
  # pass, so install.sh left that directory where it is.
  [ -d "$tool_dir/aelix" ] && [ ! -L "$tool_dir/aelix" ] \
    || fail L "a session of the install before #934 ran during this pass, so '$tool_dir/aelix' should still be its directory; it is $(ls -ld "$tool_dir/aelix" 2>&1)."
else
  [ "$(readlink "$tool_dir/aelix" 2>/dev/null)" = "$env_dir" ] \
    || fail L "uv's tool path '$tool_dir/aelix' is $(ls -ld "$tool_dir/aelix" 2>&1); install.sh makes it a symlink to '$env_dir' (#934)."
fi
ok "layout: $bin_dir/aelix -> $launcher_target"
receipt="$env_dir/uv-receipt.toml"
[ -f "$receipt" ] || fail 0 "no uv receipt at '$receipt'; uv has no record of an aelix tool install."

# -- (0) The install step before this one actually installed ----------------
# Every pass after the first would otherwise be free to do nothing and still
# find the previous pass's environment intact. `--force` rewrites the receipt,
# so it must be newer than the marker the previous assert left.
marker="$STATE_DIR/aelix-e2e-asserted"
if [ -e "$marker" ]; then
  [ -n "$(find "$receipt" -newer "$marker")" ] \
    || fail 0 "'$receipt' is not newer than the previous assert; the install step before this one did not (re)install aelix."
fi

# -- The expected version, resolved INDEPENDENTLY of the script ---------------
# install.sh resolves the tag with grep/sed over the releases JSON and parses
# SHA256SUMS with awk. This takes the tag through `gh api --jq` and the version
# through sed, so a wrong tag or a wrong wheel on either side surfaces as a
# DISAGREEMENT rather than as two copies of one bug.
#
# The repo is hard-coded, not $GITHUB_REPOSITORY: the install step leaves
# AELIX_REPO unset, so install.sh used its own default. On a fork the two differ.
repo='handochan/aelix-ai'
if [ -n "$EXPECT_TAG" ]; then
  # The pass pinned AELIX_VERSION, so install.sh skipped the API (Step 3).
  tag="$EXPECT_TAG"
else
  tag="$(gh api "repos/$repo/releases" --jq '.[0].tag_name')" \
    || fail 2 "could not resolve the newest release tag for '$repo' through gh api."
  [ -n "$tag" ] || fail 2 "gh api returned no release tag for '$repo'."
fi
sums="$(curl -fsSL "https://github.com/$repo/releases/download/$tag/SHA256SUMS")" \
  || fail 2 "could not download SHA256SUMS for '$tag'."
# Same anchor as install.sh Step 5: the meta-package is the only `aelix-` entry
# (its siblings escape the hyphen: aelix_ai-...), and a PEP 440 version never
# contains a hyphen.
expected="$(printf '%s\n' "$sums" \
  | sed -n 's/^[0-9a-fA-F]\{64\}[[:space:]][[:space:]]*\*\{0,1\}aelix-\([^-[:space:]]*\)-py3-none-any\.whl[[:space:]]*$/\1/p' \
  | head -n 1)"
[ -n "$expected" ] || fail 2 "no 'aelix-<version>-py3-none-any.whl' entry in SHA256SUMS for '$tag'."
ok "expected version (from $tag SHA256SUMS): $expected"

# The default interpreter request install.sh owes THIS release (#278).
case "$expected" in
  0.1.0b1|0.1.0b2)
    INSTALLER_PY_REQUEST="$INSTALLER_PY_BEFORE_B3"
    why="on 3.14 the openai<2.0 that $expected pins dies mid-turn (#262, #263)" ;;
  *)
    INSTALLER_PY_REQUEST="$INSTALLER_PY_SUPPORTED"
    why="no CI leg has executed an interpreter outside it (#278)" ;;
esac
ok "default interpreter request for $expected: $INSTALLER_PY_REQUEST"

# -- (1) The launcher is where Step 6 says it is ------------------------------
launcher="$bin_dir/aelix"
[ -x "$launcher" ] \
  || fail 1 "no executable launcher at '$launcher' (uv tool bin = '$bin_dir'). install.sh Step 6 promises it lands in uv's tool bin."
# `aelix` on PATH in a LATER step is not free: it holds only because the Astral
# installer appended its install dir to GITHUB_PATH (add_install_dir_to_ci_path)
# -- or the runner already had that dir on PATH. Assert it, and assert it is
# this launcher rather than some other aelix.
on_path="$(command -v aelix)" \
  || fail 1 "'aelix' is not on PATH in this step; uv's tool bin ('$bin_dir') did not reach GITHUB_PATH. PATH=$PATH"
want="$(canon "$launcher")" || fail 1 "cannot resolve '$launcher'."
got="$(canon "$on_path")" || fail 1 "cannot resolve '$on_path'."
[ "$got" = "$want" ] || fail 1 "'aelix' on PATH is '$got', not the uv tool launcher '$want'."
ok "launcher: $want"

# -- (2) --version is the version the VERIFIED manifest named -----------------
# The `==$version` pin in install.sh Step 5 is what makes Step 4's checksum
# gate binding. A different version here means a PyPI candidate outranked the
# local wheels and the gate verified artifacts the install discarded.
# `aelix --version` prints the bare PEP 440 string and nothing else.
actual="$(aelix --version 2>&1)" || fail 2 "'aelix --version' exited non-zero. Output: $actual"
[ "$actual" = "$expected" ] \
  || fail 2 "'aelix --version' printed '$actual'; SHA256SUMS for '$tag' named '$expected'."
ok "aelix --version == $actual"
# uv's own record of what it installed, as a second witness to the pin: the
# receipt of the environment the launcher runs. Not `uv tool list`, which lists
# no tool whose directory is a symlink (uv 0.11.19 and 0.13.10, ADR-0322).
grep -o '{ name = "aelix",[^}]*}' "$receipt" | grep -q "specifier = \"==$expected\"" \
  || fail 2 "the uv receipt '$receipt' does not pin aelix ==$expected: $(cat "$receipt")"

# -- (3) The interpreter is the one the pass asked for ------------------------
# install.sh Step 5 passes `--python "$AELIX_PYTHON"`, because `uv tool
# install` otherwise takes the NEWEST interpreter on the box, and for a release
# up to 0.1.0b2 that is 3.14, where the pinned openai<2.0 dies mid-turn (#262,
# #263). pyvenv.cfg rather than running the environment's python: the value uv
# wrote IS the fact being asserted.
cfg="$env_dir/pyvenv.cfg"
[ -f "$cfg" ] || fail 3 "no pyvenv.cfg at '$cfg'; cannot tell which interpreter the tool environment was built on."
py="$(sed -n 's/^[[:space:]]*version_info[[:space:]]*=[[:space:]]*\([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' "$cfg" | head -n 1)"
[ -n "$py" ] || fail 3 "no parseable 'version_info' in '$cfg': $(cat "$cfg")"
py_major="${py%%.*}"
py_minor="${py#*.}"
if [ -n "$EXPECT_PYTHON" ]; then
  [ "$py" = "$EXPECT_PYTHON" ] \
    || fail 3 "the tool environment is on Python $py; this pass requested AELIX_PYTHON=$EXPECT_PYTHON."
  request="$EXPECT_PYTHON"
else
  floor="$(printf '%s' "$INSTALLER_PY_REQUEST" | sed -n 's/^>=3\.\([0-9][0-9]*\),<3\.[0-9][0-9]*$/\1/p')"
  ceiling="$(printf '%s' "$INSTALLER_PY_REQUEST" | sed -n 's/^>=3\.[0-9][0-9]*,<3\.\([0-9][0-9]*\)$/\1/p')"
  { [ -n "$floor" ] && [ -n "$ceiling" ]; } \
    || fail 3 "INSTALLER_PY_REQUEST '$INSTALLER_PY_REQUEST' is not the '>=3.N,<3.M' shape this script checks."
  if [ "$py_major" -ne 3 ] || [ "$py_minor" -lt "$floor" ] || [ "$py_minor" -ge "$ceiling" ]; then
    fail 3 "the tool environment is on Python $py; install.sh requests '$INSTALLER_PY_REQUEST' by default for $expected, and outside that range $why."
  fi
  request="$INSTALLER_PY_REQUEST"
fi
# The request uv recorded. For the empty-AELIX_PYTHON pass this is the sharper
# witness: `--python ""` is accepted by uv and IGNORED, so an empty value that
# reached uv would record no request at all (#263).
recorded="$(sed -n 's/^python[[:space:]]*=[[:space:]]*"\(.*\)"[[:space:]]*$/\1/p' "$receipt" | tr -d ' ')"
[ "$recorded" = "$request" ] \
  || fail 3 "uv recorded the interpreter request '$recorded' in '$receipt'; this pass expected '$request'."
ok "tool interpreter: Python $py (request '$recorded')"

# -- (3b) The extras are the ones the pass asked for --------------------------
# `AELIX_EXTRAS=` installs the bare CLI: POSIX-only behaviour (an empty
# variable does not exist on Windows) that nothing else executes. The aelix
# entry, not the `requirements` line: since #926 a receipt that carries an
# extension is written one requirement per line.
req_line="$(grep -o '{ name = "aelix",[^}]*}' "$receipt" | head -n 1)"
[ -n "$req_line" ] || fail 3 "no aelix requirement in '$receipt': $(cat "$receipt")"
if [ -n "$EXPECT_EXTRAS" ]; then
  printf '%s\n' "$req_line" | grep -q "extras = \[\"$EXPECT_EXTRAS\"\]" \
    || fail 3 "uv recorded '$req_line'; this pass asked for aelix[$EXPECT_EXTRAS]."
  "$env_dir/bin/python" -c 'import prompt_toolkit' 2>/dev/null \
    || fail 3 "aelix[$EXPECT_EXTRAS] was requested but prompt_toolkit (the tui extra) is not importable in the tool environment."
else
  case "$req_line" in
    *extras*) fail 3 "uv recorded '$req_line'; this pass set AELIX_EXTRAS= and asked for the bare CLI." ;;
  esac
  if "$env_dir/bin/python" -c 'import prompt_toolkit' 2>/dev/null; then
    fail 3 "AELIX_EXTRAS= asked for the bare CLI, but prompt_toolkit (the tui extra) is installed in the tool environment."
  fi
fi
ok "extras: '${EXPECT_EXTRAS}' (receipt: $req_line)"

# -- (5) The extension installed before this pass was carried over (#926) ----
# install.sh reads the old environment before `uv tool install --force` and
# hands what it holds to the reinstall as --with-requirements: the extension is
# still discovered by the new aelix, and the new receipt names it, which is
# what lets every later `uv tool` operation keep it.
has_extension() {
  aelix extension list 2>&1 | grep -q "\[$EXPECT_EXTENSION "
}
if [ -n "$EXPECT_EXTENSION" ]; then
  has_extension \
    || fail 5 "'aelix extension list' does not show $EXPECT_EXTENSION after the re-run; install.sh did not carry it: $(aelix extension list 2>&1)"
  grep -q "name = \"$EXPECT_EXTENSION\"" "$receipt" \
    || fail 5 "the new receipt does not name $EXPECT_EXTENSION, so a later \`uv tool\` operation would drop it: $(cat "$receipt")"
  ok "extension carried over: $EXPECT_EXTENSION (discovered, and in the receipt)"
fi

# -- (6) `uv tool upgrade aelix` keeps it (#926) ------------------------------
# Every `uv tool` operation syncs the environment to the receipt, so this is
# the receipt entry doing its job. The receipt also records install.sh's
# --find-links directory, which install.sh deleted, and with it missing the
# upgrade exits 1 before it syncs anything (RELEASING.md, #383's U2) - which
# would keep the extension for the wrong reason. The directory is made again,
# empty, for the upgrade, and removed after it.
if [ -n "$EXPECT_EXTENSION" ] && [ -n "$EXPECT_UPGRADE_KEEPS" ]; then
  links="$(sed -n 's|^find-links[[:space:]]*=[[:space:]]*\["file://\([^"]*\)".*|\1|p' "$receipt" | head -n 1)"
  made=""
  if [ -n "$links" ] && [ ! -e "$links" ]; then
    mkdir -p "$links" && made="$links"
  fi
  upgrade_out="$(uv tool upgrade aelix 2>&1)" \
    || fail 6 "'uv tool upgrade aelix' failed: $upgrade_out"
  [ -z "$made" ] || rmdir "$made"
  has_extension \
    || fail 6 "'uv tool upgrade aelix' removed $EXPECT_EXTENSION: $upgrade_out"
  ok "uv tool upgrade aelix kept $EXPECT_EXTENSION ($upgrade_out)"
fi

# -- (4) The temp dir was cleaned ---------------------------------------------
# install.sh makes its download dir with a bare `mktemp -d` and removes it in
# its EXIT, INT and TERM traps. Ask mktemp itself where that lands -- the same
# call as the script, so TMPDIR resolution cannot diverge (macOS's mktemp does
# not even read TMPDIR for a bare -d). The name is generic, so a leftover is
# recognised by what install.sh puts in it.
probe="$(mktemp -d)" || fail 4 "mktemp -d failed."
temp_root="$(dirname "$probe")"
rmdir "$probe"
leftovers=""
for d in "$temp_root"/*/ "$temp_root"/.[!.]*/; do
  [ -d "$d" ] || continue
  if [ -e "$d/.wheels" ] || [ -e "$d/SHA256SUMS" ] || [ -e "$d/uv-install.sh" ] || [ -e "$d/releases.json" ]; then
    leftovers="$leftovers ${d%/}"
  fi
done
[ -z "$leftovers" ] || fail 4 "install.sh left its download dir(s) under '$temp_root':$leftovers"
ok "temp dir cleaned under $temp_root"

mkdir -p "$STATE_DIR"
touch "$marker"
ok "all post-conditions hold."
