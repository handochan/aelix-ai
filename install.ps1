# Aelix installer for Windows -- EXPERIMENTAL.
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1 | iex"
#
# EXPERIMENTAL (#106). What CI measures: this script runs end to end on
# windows-latest, under both pwsh 7 and Windows PowerShell 5.1 (the
# `install.ps1 e2e (pwsh)` / `install.ps1 e2e (powershell)` jobs in
# .github/workflows/ci.yml), and CI runs the full test suite on the same
# runner under 3.11, 3.12, 3.13 and 3.14. What CI does not cover: the agent itself. That
# was hand-checked on one Windows host, by one person, in one locale
# (2026-09-09) -- no second machine and no long run. Since #934 the e2e jobs
# also upgrade, from an install of v0.1.0 made by this line before #934, while an
# aelix session of it runs, and again under a session of the new layout
# (ADR-0322). Known gaps live in SLICE-STATUS.md; the README's "Platform
# support" section is the canonical statement. Treat a successful install as the
# beginning of the test, not the end of it.
#
# It mirrors install.sh step for step: download the release wheels from the
# GitHub Release, verify each one against the published SHA256SUMS manifest (a
# hard security gate -- any mismatch aborts), then install the `aelix` CLI with
# uv PINNED to the exact version that manifest named. Third-party dependencies
# resolve from PyPI as usual; the four first-party wheels come from the
# checksum-verified download (uv --find-links, never --no-index). The pin is
# what makes the gate binding rather than advisory -- see Step 5.
#
# Re-running it upgrades while aelix runs (#934, ADR-0322): each release goes to
# a directory of its own under %LOCALAPPDATA%\aelix\versions, and a junction
# behind the never-rewritten aelix.exe launcher switches to it once it starts;
# open sessions keep their version until restarted -- see Step 5a.
#
# Configuration (all optional, via environment):
#   AELIX_VERSION  Pin an exact release tag (e.g. v0.1.0; Windows needs
#                  v0.1.0-beta.2 or newer). Default: resolve the newest release
#                  from the GitHub API, a pre-release included.
#   AELIX_EXTRAS   Extras to install, consumed as aelix[$AELIX_EXTRAS].
#                  Default `tui` (interactive terminal UI), which is the ONLY
#                  extra. This line used to offer `tui,images` for inline image
#                  rendering; that extra was deleted with the renderer it
#                  installed (#163, ADR-0223). Following the old advice would
#                  not have failed loudly either: uv only WARNS on an extra a
#                  package does not have ("does not have an extra named ...")
#                  and installs the rest, so the promise would simply not have
#                  been kept.
#                  DIVERGENCE from install.sh: there, a set-but-empty
#                  AELIX_EXTRAS installs the bare CLI. Windows cannot express
#                  that -- assigning '' to an environment variable DELETES it,
#                  so an empty value is indistinguishable from unset and falls
#                  back to `tui`. For the bare CLI, install `aelix` yourself:
#                  `uv tool install --force --find-links <dir> aelix`.
#   AELIX_REPO     GitHub owner/repo. Default `handochan/aelix-ai`.
#   AELIX_PYTHON   uv interpreter request for the tool environment. Default:
#                  chosen from the release being installed (Step 5, #278):
#                  `>=3.11,<3.15` for 0.1.0 and later, which pin
#                  openai>=2.7.2 and run on 3.14; `>=3.11,<3.14` for 0.1.0b2
#                  and earlier, whose pinned openai<2.0 dies mid-turn on 3.14
#                  (#262). CI runs 3.11 through 3.14, each a test leg on ubuntu
#                  and windows, and tests/test_ci_python_matrix.py holds the
#                  matrix equal to the newer range.
#                  Set it to override, e.g. AELIX_PYTHON=3.12. An EMPTY
#                  value means the default, not "no constraint"; widen it
#                  explicitly with AELIX_PYTHON='>=3.11'.
#   UV_VERSION     The uv version Step 2 installs when no uv is on PATH, with
#                  Astral's installer for that version
#                  (https://astral.sh/uv/<UV_VERSION>/install.ps1). Default: the
#                  newest. A uv already on PATH is used as it is.
#   GITHUB_TOKEN   Optional; sent as a Bearer token on GitHub API calls to
#                  avoid the 60/hr unauthenticated rate limit.
#
# ASCII ONLY, on purpose. Do not reintroduce em dashes, box drawing or
# ellipses; the rest of this repo uses them freely, this one file cannot. It
# ships without a BOM, and Windows PowerShell 5.1 decodes a BOM-less script as
# the ANSI code page rather than as UTF-8. On the runner that is CP1252, where
# the third byte of a UTF-8 em dash, 0x94, decodes to U+201D RIGHT DOUBLE
# QUOTATION MARK, a character the PowerShell tokenizer accepts as a double
# quote. The em dash that used to sit inside Step 4's error string therefore
# CLOSED that string early and the parse collapsed into "Missing closing brace
# in statement block", pointing at the outer try below: job 100989402525, the
# first execution of this file on a Windows host. pwsh 7 was
# unaffected because Get-Content defaults to UTF-8 there, and so is
# `irm <url> | iex` because raw.githubusercontent.com sends charset=utf-8,
# which is why nothing before that run caught it.
# tests/packaging_gate/test_install_ps1_parity.py holds the invariant.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# -- Step 0: preamble --------------------------------------------------------
$AelixVersion = if ($env:AELIX_VERSION) { $env:AELIX_VERSION } else { '' }
$AelixExtras  = if ($null -ne $env:AELIX_EXTRAS) { $env:AELIX_EXTRAS } else { 'tui' }
$AelixRepo    = if ($env:AELIX_REPO) { $env:AELIX_REPO } else { 'handochan/aelix-ai' }
# Empty means the default, as in install.sh: `if ($env:X)` is false for an
# empty string. The default depends on the release, so Step 5 fills it in.
$AelixPython  = if ($env:AELIX_PYTHON) { $env:AELIX_PYTHON } else { '' }
$UvVersion    = if ($env:UV_VERSION) { $env:UV_VERSION } else { '' }
$GithubToken  = if ($env:GITHUB_TOKEN) { $env:GITHUB_TOKEN } else { '' }

# The two default interpreter requests Step 5 chooses between (#278, ADR-0265),
# the same two values as install.sh's py_supported / py_before_b3. Releases from
# 0.1.0 on pin openai>=2.7.2,<3 and run on 3.11 through 3.14, each a CI leg.
# 0.1.0b2 and earlier pin openai<2.0, which dies mid-turn on 3.14 (#262), and
# AELIX_VERSION can still install them.
$PySupported = '>=3.11,<3.15'
$PyBeforeB3  = '>=3.11,<3.14'

# The default interpreter request for aelix release $Version (the PEP 440
# string Step 5 reads from the verified SHA256SUMS, e.g. 0.1.0). Mirrors
# install.sh's python_request_for: the wider range only for a version this can
# PROVE is 0.1.0b3 or later (no 0.1.0b3 was published: 0.1.0 is the first
# release past 0.1.0b2): N.N.N with an optional aN / bN / rcN, compared as
# numbers, so 0.1.0b10 is after 0.1.0b3; anything else keeps the older range,
# which every release ever published runs on.
function Get-PythonRequest {
    param([string]$Version)
    # [regex]::Match rather than -match: no $Matches automatic variable whose
    # population rules differ between hosts, and .NET's default is
    # case-sensitive, like the awk in install.sh.
    $m = [regex]::Match($Version, '^([0-9]+)\.([0-9]+)\.([0-9]+)(?:(a|b|rc)([0-9]+))?$')
    if (-not $m.Success) { return $PyBeforeB3 }
    $kind = 3
    $num = 0
    if ($m.Groups[4].Success) {
        if ($m.Groups[4].Value -ceq 'a') { $kind = 0 }
        if ($m.Groups[4].Value -ceq 'b') { $kind = 1 }
        if ($m.Groups[4].Value -ceq 'rc') { $kind = 2 }
        $num = [long]$m.Groups[5].Value
    }
    $got = @([long]$m.Groups[1].Value, [long]$m.Groups[2].Value, [long]$m.Groups[3].Value, $kind, $num)
    $want = @(0, 1, 0, 1, 3)
    for ($i = 0; $i -lt 5; $i++) {
        if ($got[$i] -gt $want[$i]) { return $PySupported }
        if ($got[$i] -lt $want[$i]) { return $PyBeforeB3 }
    }
    return $PySupported
}

function Write-Log { param([string]$Message) Write-Host "aelix-install: $Message" }
function Write-Err { param([string]$Message) Write-Host "aelix-install: $Message" -ForegroundColor Red }
function Stop-WithError {
    param([string]$Message)
    Write-Err "ERROR: $Message"
    exit 1
}

function Test-Have {
    param([string]$Name)
    $null -ne (Get-Command $Name -ErrorAction SilentlyContinue)
}

# TLS 1.2 for Windows PowerShell 5.1, whose default can still be TLS 1.0 and
# which GitHub refuses. Harmless on PowerShell 7.
[Net.ServicePointManager]::SecurityProtocol =
    [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("aelix-install-" + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null

# Step 5 sets these (#934): the version directory this run builds, whether this
# run has begun moving the junction, whether aelix was switched to it (or a switch
# to it is pending), and the install lock it holds. A run that stops before the
# switch removes what it built, so the aelix that was installed stays as it was.
$newRoot = ''
$switching = $false
$switched = $false
$lockHeld = ''

try {
    # Plain download (no auth header), the Invoke-WebRequest analogue of `dl`.
    function Get-File {
        param([string]$Url, [string]$OutFile)
        # -UseBasicParsing: PowerShell 5.1 otherwise wants Internet Explorer's
        # engine, which is absent on Server Core and on stripped images.
        Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing
    }

    # GitHub API GET with JSON accept header and optional Bearer token.
    function Get-GitHubApi {
        param([string]$Url)
        $headers = @{ 'Accept' = 'application/vnd.github+json'; 'User-Agent' = 'aelix-install' }
        if ($GithubToken) { $headers['Authorization'] = "Bearer $GithubToken" }
        Invoke-RestMethod -Uri $Url -Headers $headers -UseBasicParsing
    }

    # -- Step 1: prerequisites -----------------------------------------------
    # Nothing to check that install.sh checks: Invoke-WebRequest replaces
    # curl/wget and Get-FileHash replaces sha256sum, both built in since
    # PowerShell 4. The one hard requirement is the PowerShell version itself.
    if ($PSVersionTable.PSVersion.Major -lt 5) {
        Stop-WithError "need PowerShell 5.1 or newer (found $($PSVersionTable.PSVersion))."
    }

    # -- Step 2: uv bootstrap (idempotent) -----------------------------------
    if (Test-Have 'uv') {
        Write-Log "uv already installed ($((Get-Command uv).Source))."
    } else {
        Write-Log 'installing uv (Astral)...'
        try {
            # Piped into Invoke-Expression rather than saved and executed:
            # Invoke-WebRequest -OutFile stamps a downloaded .ps1 with the
            # mark-of-the-web, which the execution policy then blocks even
            # under -ExecutionPolicy Bypass on the OUTER script. This is also
            # the form Astral documents for Windows. Same trust model as
            # install.sh, which pipes the same vendor's script into `sh`.
            #
            # Invoke-RestMethod, NOT (Invoke-WebRequest ...).Content. The 200
            # that ends the astral.sh redirect chain carries NO Content-Type
            # header at all (`curl -sSIL https://astral.sh/uv/install.ps1`), so
            # PowerShell cannot tell the body is text and IWR hands .Content
            # back as a byte[]; Invoke-Expression then refuses it with "Cannot
            # convert 'System.Byte[]' to the type 'System.String' required by
            # parameter 'Command'". That is how this script died on its first
            # real Windows execution: job 100989402205, pwsh 7.6.5. IRM
            # decodes the same headerless body to a String, measured
            # on pwsh 7.6.5, and `irm | iex` is the form Astral documents.
            #
            # UV_VERSION picks Astral's installer for that version, as install.sh
            # does: each installer installs its own version only ($app_version in
            # it). Until #464's fix round this set UV_INSTALL_VERSION, which no
            # Astral installer reads (0.13.12's has no such name).
            # https://astral.sh/uv/<version>/install.ps1 redirects to that
            # release's uv-installer.ps1 (measured for 0.4.30, 0.5.6 and 0.11.19).
            $uvUrl = 'https://astral.sh/uv/install.ps1'
            if ($UvVersion) { $uvUrl = "https://astral.sh/uv/$UvVersion/install.ps1" }
            $uvScript = Invoke-RestMethod -Uri $uvUrl -UseBasicParsing
        } catch {
            Stop-WithError "failed to download the uv installer from ${uvUrl}: $($_.Exception.Message)"
        }
        # With $HOME empty and none of the directories below named, Astral's
        # installer 0.13.12 has nowhere to put uv: it throws 'could not find a
        # valid path to install to' (lines 486-488) and its own catch runs `exit 1`
        # (lines 671-676), which ends this script too, as `exit` inside
        # Invoke-Expression does (measured under pwsh 7.6.5 with a stand-in that
        # exits): no message after it is printed. So it is said first (#464 item
        # 1, Codex review Y7), and again when the installer throws instead.
        $uvHomeNote = ''
        if (-not $HOME) {
            $uvHomeNote = "`$HOME is empty: the uv installer puts uv in `$HOME\.local\bin unless UV_INSTALL_DIR, CARGO_DIST_FORCE_INSTALL_DIR, UV_UNMANAGED_INSTALL, XDG_BIN_HOME or XDG_DATA_HOME names another directory."
            if (-not ($env:UV_INSTALL_DIR -or $env:CARGO_DIST_FORCE_INSTALL_DIR -or $env:UV_UNMANAGED_INSTALL -or $env:XDG_BIN_HOME -or $env:XDG_DATA_HOME)) {
                Write-Log "$uvHomeNote None is set, so it may stop with no place to put uv."
            }
        }
        try {
            Invoke-Expression $uvScript
        } catch {
            Stop-WithError "uv install failed: $($_.Exception.Message)$(if ($uvHomeNote) { ' ' + $uvHomeNote })"
        }
        # Make uv visible to THIS process. Look where the Astral installer put it,
        # in ITS order (uv's install.ps1 0.13.12, Install-Binary, lines 396-488):
        # UV_INSTALL_DIR, then CARGO_DIST_FORCE_INSTALL_DIR, then
        # UV_UNMANAGED_INSTALL (each a flat directory, or <dir>\bin when it is a
        # cargo home), then XDG_BIN_HOME, then XDG_DATA_HOME\..\bin, then
        # $HOME\.local\bin. That script ran just above through Invoke-Expression,
        # in this session, so its $HOME is this one's. The first directory holding
        # uv wins, as in install.sh (#279). Until #462 this looked only in
        # .local\bin under USERPROFILE, so a uv installed anywhere else stopped
        # the line right after installing uv.
        #
        # Which of <dir> and <dir>\bin comes first is Astral's rule for a cargo
        # home (its lines 411-425): a directory named above that is $env:CARGO_HOME,
        # else $HOME\.cargo (Join-Path, compared with -eq after its \\ -> \), gets
        # the cargo-home layout, uv in <dir>\bin, and any other the flat one. Until
        # #462's fix round <dir> came first for every one, so a stale <dir>\uv.exe
        # beat the uv just put in a cargo home's bin (Codex review Y5). The other
        # place stays in the list, as in install.sh: Astral's installers before
        # 0.5.0, which UV_VERSION can ask for, put UV_INSTALL_DIR's uv in <dir>\bin
        # and, with nothing named, in the cargo home's bin, the last place here.
        $uvExe = if ([IO.Path]::DirectorySeparatorChar -eq '\') { 'uv.exe' } else { 'uv' }
        $uvCargo = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $(if ($HOME) { $HOME } else { '.' }) '.cargo' }
        $uvDirs = @($env:UV_INSTALL_DIR, $env:CARGO_DIST_FORCE_INSTALL_DIR, $env:UV_UNMANAGED_INSTALL, $env:XDG_BIN_HOME)
        if ($env:XDG_DATA_HOME) { $uvDirs += [IO.Path]::Combine($env:XDG_DATA_HOME, '..', 'bin') }
        if ($HOME) { $uvDirs += [IO.Path]::Combine($HOME, '.local', 'bin') }
        if ($env:CARGO_HOME) { $uvDirs += $env:CARGO_HOME } elseif ($HOME) { $uvDirs += Join-Path $HOME '.cargo' }
        $uvBin = ''
        $uvTried = ''
        foreach ($dir in $uvDirs) {
            if (-not $dir) { continue }
            $pair = @($dir, [IO.Path]::Combine($dir, 'bin'))
            if ($dir.Replace('\\', '\') -eq $uvCargo) { $pair = @($pair[1], $pair[0]) }
            foreach ($candidate in $pair) {
                $uvTried += " '$candidate'"
                if (Test-Path -LiteralPath ([IO.Path]::Combine($candidate, $uvExe)) -PathType Leaf) { $uvBin = $candidate; break }
            }
            if ($uvBin) { break }
        }
        # Without $HOME there is no ~\.local\bin to look in, and with none of the
        # variables above set either, the list is empty (#464): the message says why.
        # (Astral's installer 0.13.12 stops first in that case, by code reading: it
        # throws 'could not find a valid path to install to', lines 486-488, and its
        # catch exits 1, lines 671-676; that script does not run on macOS to measure.)
        if (-not $uvBin) {
            if ($HOME) {
                Stop-WithError "uv still not found after install (looked in:$uvTried); add the directory the uv installer named above to PATH and re-run."
            } elseif ($uvTried) {
                Stop-WithError "uv still not found after install (looked in:$uvTried; not in `$HOME\.local\bin, because `$HOME is empty); add the directory the uv installer named above to PATH and re-run."
            }
            Stop-WithError "uv still not found after install: `$HOME is empty, and none of UV_INSTALL_DIR, CARGO_DIST_FORCE_INSTALL_DIR, UV_UNMANAGED_INSTALL, XDG_BIN_HOME and XDG_DATA_HOME is set, which name where the uv installer puts uv, so there was no directory to look in; add the directory the uv installer named above to PATH and re-run."
        }
        $env:PATH = $uvBin + [IO.Path]::PathSeparator + $env:PATH
        if (-not (Test-Have 'uv')) {
            Stop-WithError "uv still not found after install; add '$uvBin' to PATH and re-run."
        }
    }

    # -- Step 3: resolve the release tag -------------------------------------
    if ($AelixVersion) {
        $tag = $AelixVersion
        Write-Log "using pinned release tag: $tag"
    } else {
        Write-Log 'resolving the newest release from GitHub...'
        try {
            $releases = Get-GitHubApi -Url "https://api.github.com/repos/$AelixRepo/releases"
        } catch {
            Stop-WithError "failed to query the GitHub releases API for '$AelixRepo': $($_.Exception.Message)"
        }
        # The list endpoint is newest-first and INCLUDES pre-releases (unlike
        # /releases/latest), so the first tag_name is the newest release, a
        # pre-release included.
        $tag = @($releases)[0].tag_name
        if (-not $tag) {
            Stop-WithError 'could not resolve a release tag; pin one with AELIX_VERSION=vX.Y.Z.'
        }
        Write-Log "newest release tag: $tag"
    }

    # -- Step 4: download + verify (the integrity gate) ----------------------
    $base = "https://github.com/$AelixRepo/releases/download/$tag"

    Write-Log 'downloading SHA256SUMS...'
    $sumsPath = Join-Path $tmp 'SHA256SUMS'
    try {
        Get-File -Url "$base/SHA256SUMS" -OutFile $sumsPath
    } catch {
        Stop-WithError "SHA256SUMS not found for '$tag' at $base -- is the Release published? $($_.Exception.Message)"
    }

    # Parse `<hex>  <name>` into a name -> hash map (sha256sum's two-space form).
    $sums = @{}
    foreach ($line in Get-Content -LiteralPath $sumsPath) {
        if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(\S+)\s*$') {
            $sums[$Matches[2]] = $Matches[1]
        }
    }

    # The four first-party wheels are pure py3-none-any; sdists are not needed.
    $wheels = @($sums.Keys | Where-Object { $_ -like 'aelix*.whl' } | Sort-Object)
    if ($wheels.Count -eq 0) {
        Stop-WithError "no 'aelix*.whl' entries in SHA256SUMS for '$tag'."
    }

    foreach ($name in $wheels) {
        Write-Log "downloading $name..."
        $dest = Join-Path $tmp $name
        try {
            Get-File -Url "$base/$name" -OutFile $dest
        } catch {
            Stop-WithError "failed to download $name from $base : $($_.Exception.Message)"
        }
        $expected = $sums[$name]
        if (-not $expected) {
            Stop-WithError "SECURITY: $name is absent from SHA256SUMS; aborting."
        }
        $actual = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
        # Get-FileHash returns uppercase; the manifest is lowercase.
        if ($actual -ine $expected) {
            Stop-WithError "SECURITY: checksum mismatch for $name; aborting."
        }
        Write-Log "verified $name"
    }

    # -- Step 5: install (hybrid: local verified wheels + PyPI for the rest) --
    # The version pin below is LOAD-BEARING, not cosmetic. --find-links only
    # ADDS candidates; the PyPI index stays enabled (third-party deps need it),
    # and uv then resolves the best candidate across BOTH sources. Requesting
    # the bare name `aelix` therefore lets a PyPI release of that name outrank
    # the local wheels -- and the SHA256SUMS gate in Step 4 would have verified
    # artifacts that this very command discards. Pinning to the exact version
    # named by the verified manifest is what closes that gap: only the
    # checksum-verified wheel can satisfy `==$version`.
    #
    # The version is parsed from the wheel FILENAME, never from the tag: a tag
    # is `v0.1.0-beta.1` while PEP 440 normalizes the same release to
    # `0.1.0b1`, so the tag is not a usable version specifier. The
    # meta-package wheel is `aelix-<VER>-py3-none-any.whl`; its siblings escape
    # the hyphen in their distribution name to an underscore (`aelix_ai-...`,
    # `aelix_agent_core-...`, `aelix_coding_agent-...`), so an `aelix-` prefix
    # matches the meta-package alone. A PEP 440 version can never itself
    # contain a hyphen, which is what makes the `-`-delimited split
    # unambiguous.
    $version = $null
    foreach ($name in $wheels) {
        # -match is case-insensitive, matching the shell's filename handling.
        if ($name -match '^aelix-([^-]+)-py3-none-any\.whl$') {
            $version = $Matches[1]
            break
        }
    }
    if (-not $version) {
        Stop-WithError "could not parse the aelix version from SHA256SUMS for '$tag' (no 'aelix-<version>-py3-none-any.whl' entry)."
    }

    $target = if ($AelixExtras) { "aelix[$AelixExtras]==$version" } else { "aelix==$version" }

    # The interpreter request: AELIX_PYTHON when it is set and non-empty, else
    # the default for THIS release (see WHICH RANGE below).
    if (-not $AelixPython) { $AelixPython = Get-PythonRequest $version }

    Write-Log "installing $target with uv (version pinned from the verified SHA256SUMS)..."
    Write-Log "interpreter request: $AelixPython"
    # --find-links ADDS the four checksum-verified local wheels as candidates;
    # the default PyPI index stays enabled so third-party dependencies resolve.
    # Never use --no-index (it would make transitive deps unresolvable).
    # Since #934 every install builds in a directory of its own that did not
    # exist before (Step 5a below); --force is what lets the add-back further
    # down install into that same new directory again.
    #
    # --python IS THE INTERPRETER GATE (#263). `uv tool install` consults
    # NEITHER .python-version (3.12) NOR uv.lock; it resolves an interpreter
    # fresh and takes the NEWEST one it can find. Measured on a box carrying
    # 3.11 through 3.14, the unflagged `uv tool install --force
    # aelix==0.1.0b2` built its environment on Python 3.14.5, an interpreter
    # CI has never executed. There `openai<2.0` dies, because 3.14 made
    # `typing.Union[...]` slotted while openai/_models.py:697 still writes an
    # attribute onto it:
    #
    #   AttributeError: 'typing.Union' object has no attribute
    #                   '__discriminator__' and no __dict__ for setting new
    #                   attributes                                      (#262)
    #
    # That failure is LATENT, which is why no smoke test caught it:
    # construct_type validates the union through pydantic FIRST and only falls
    # through to that write when validation fails. So `-p "say OK"` SUCCEEDS
    # on 3.14 and a real agent turn does not, measured both ways against the
    # model named in #262.
    #
    # A RANGE, not `--python 3.13`: a single version forces a download even on
    # a box where 3.12 is installed and fine. With the range uv takes any local
    # interpreter inside it and downloads only when it has none (measured both
    # ways, on the 3.11-3.13 range).
    #
    # THIS FLAG IS PERMANENT, NOT A STOPGAP. An earlier draft of this comment
    # said the opposite, that #192's `requires-python` bound would retire it.
    # That was measured on the wrong path and is false. `uv tool install`
    # chooses the interpreter BEFORE it resolves, so a published wheel's own
    # Requires-Python ceiling never steers it. Against a wheel declaring
    # `Requires-Python: <3.14,>=3.11`, on a box carrying 3.11 through 3.14:
    #
    #   uv tool install --find-links <dir> pkg==0.1.0 -> 3.14.5, exit 0, and
    #                                                    the package IMPORTS
    #   uv tool install <the .whl file>               -> 3.14.5
    #   uv tool install <a local project dir>         -> 3.13.13  <- only one
    #   pip install --find-links <dir> pkg            -> refuses, "requires a
    #                                                    different Python"
    #
    # The first line is this script's path. Only the project-directory path
    # reads the ceiling, and no user of this script takes it. A
    # `requires-python` bound is still worth having, because it makes `pip
    # install aelix` refuse cleanly instead of breaking later (#192 left it to
    # #278), but it does not retire this flag.
    #
    # WHICH RANGE (#278, ADR-0265). 3.14 is supported from 0.1.0 on: that
    # release pins openai>=2.7.2, the first openai that does not write onto
    # typing.Union, and CI runs 3.14 on ubuntu and windows. But this script
    # installs whatever AELIX_VERSION names, and 0.1.0b2 carries openai<2.0
    # forever: a default that simply widened would hand a pinned
    # AELIX_VERSION=v0.1.0-beta.2 install exactly the crash this flag was added
    # to stop. So the request is derived from the release being installed:
    # Get-PythonRequest gives '>=3.11,<3.15' to 0.1.0b3 and later and keeps
    # '>=3.11,<3.14' for anything older or unparseable. The version is the one
    # parsed above from the VERIFIED manifest, never the tag.
    #
    # THE EXTENSIONS IN THE CURRENT ENVIRONMENT (#926, ADR-0321), as install.sh.
    # `uv tool install --force` rebuilds the tool environment from its
    # uv-receipt.toml, and an extension `aelix extension install` put there with
    # `uv pip install` is not in it, so a re-run of this script used to delete
    # every extension. Before the install the current environment's OWN python
    # reads what it holds (carry.py below, `collect`); the install takes it as
    # --with-requirements, so it lands in the new receipt; the NEW environment's
    # python (`check`) keeps an extension only when the bytes of its files hash as
    # before. When the install fails with them, aelix is installed alone and they
    # are added back one at a time, so one extension uv cannot install with this
    # release leaves the others in; each one left out is named. An extension never
    # fails the update. Since #934 every one of those installs goes into the NEW
    # version directory (Step 5a), and the current environment is only read.
    #
    # -- Step 5a: a new version beside the running one (#934, ADR-0322) -----
    # Until #934 this step ran `uv tool install --force` on the one tool
    # environment, and uv (from 0.11.0) deletes that environment entry by entry
    # before it builds the new one, with no rollback. A running aelix holds its
    # launcher, python.exe and .pyd files, so the deletion stopped half-way with
    # os error 5 or 32 and left neither version working (#934's table, Windows
    # PowerShell 5.1 and uv 0.13.10). So the install never touches the
    # environment that runs; an open session keeps its version until it is
    # restarted:
    #
    # * each install builds a NEW directory, $vroot\<version> (or <version>.<k>,
    #   the first k free) under %LOCALAPPDATA%\aelix\versions, with UV_TOOL_DIR
    #   and UV_TOOL_BIN_DIR pointing into it;
    # * the launcher in uv's tool bin (aelix.exe, a uv trampoline) is never
    #   written once it exists: a running one cannot be deleted or renamed
    #   (WinError 32, run 46427883479). It starts <uv tool dir>\aelix\Scripts\
    #   python.exe, so that path becomes a junction, and the switch points the
    #   junction at the new environment: a junction made beside it, the old one
    #   removed with a non-recursive directory delete (the reparse point only,
    #   never what it points at), the new one renamed into place (12 ms in run
    #   46429387318). The trampoline resolves the junction each time it starts
    #   (uv-trampoline bounce.rs, dunce::canonicalize), so a session runs from
    #   the real path of its version and keeps it after a switch (same run);
    # * only an environment whose own aelix.exe prints the version it was built
    #   for is switched to;
    # * a version directory, or a pre-#934 tool directory moved aside, is
    #   deleted only when no process runs from it (Win32_Process ExecutablePath
    #   under it); one that is in use stays for a later install;
    # * one install at a time: a directory $vroot\.lock with the pid inside.
    # A pre-#934 install (uv's tool path is a real directory) is moved aside and
    # replaced by the junction when nothing runs from it. While something does,
    # the new version waits beside it: $vroot\.pending names it, and a hidden
    # waiter (powershell running $vroot\.waiter.ps1) makes the switch once the
    # last of those processes has closed. With no launcher at all (a first
    # install), uv's own install makes one with the default directories, and it
    # is moved aside at once the same way.
    $layoutSource = @'
function Get-PathKind {
    # 'none', 'link' (a junction or symlink, also one whose target is gone), 'dir' or 'file'.
    param([string]$Path)
    try { $a = [IO.File]::GetAttributes($Path) } catch { return 'none' }
    if ($a -band [IO.FileAttributes]::ReparsePoint) { return 'link' }
    if ($a -band [IO.FileAttributes]::Directory) { return 'dir' }
    return 'file'
}
function Get-LinkTarget {
    # Where the junction at $Path points, or '' when that cannot be read.
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    $target = ''
    if ($null -ne $item -and $item.PSObject.Properties['Target']) {
        $target = [string](@($item.Target) | Where-Object { $_ } | Select-Object -First 1)
    }
    # A reparse point that is not a link (a cloud-files placeholder) has no target,
    # and the cast above then gives $null (#934 review of round 3's fix, F1).
    if (-not $target) { return '' }
    if ($target.StartsWith('\??\')) { $target = $target.Substring(4) }
    return $target
}
function New-DirLink {
    param([string]$Path, [string]$Target)
    if ([IO.Path]::DirectorySeparatorChar -eq '\') {
        $ErrorActionPreference = 'Continue'
        $PSNativeCommandUseErrorActionPreference = $false
        $out = (& cmd /c mklink /J "$Path" "$Target" 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0) { throw "mklink /J failed for $Path -> $Target`: $out" }
    } else {
        # Only tests take this arm: tests/packaging_gate runs this step under pwsh on Linux and macOS.
        New-Item -ItemType SymbolicLink -Path $Path -Target $Target | Out-Null
    }
}
function Set-ToolLink {
    # Point the junction $ToolLink at $Target: a new junction beside it, the old one
    # removed (the reparse point only), the new one renamed into place. When the
    # rename fails, the old junction is put back before the error goes on.
    param([string]$ToolLink, [string]$Target)
    $staged = $ToolLink + '.switch-' + $PID
    if ((Get-PathKind $staged) -eq 'link') { [IO.Directory]::Delete($staged) }
    New-DirLink $staged $Target
    $previous = ''
    if ((Get-PathKind $ToolLink) -eq 'link') {
        $previous = Get-LinkTarget $ToolLink
        [IO.Directory]::Delete($ToolLink)
    }
    try {
        [IO.Directory]::Move($staged, $ToolLink)
    } catch {
        if ($previous -and (Get-PathKind $ToolLink) -eq 'none') { New-DirLink $ToolLink $previous }
        if ((Get-PathKind $staged) -eq 'link') { [IO.Directory]::Delete($staged) }
        throw
    }
}
function Get-FullDir {
    # $Path as a full path with no trailing separator, for comparing directories
    # case-insensitively (NTFS) however they were spelled; '' when it is not a path.
    param([string]$Path)
    if (-not $Path) { return '' }
    try { return [IO.Path]::GetFullPath($Path).TrimEnd('\', '/') } catch { return '' }
}
function Test-LinkLeadsInto {
    # True when uv's tool path $ToolLink (the junction, or the directory an install
    # before #934 made) is $Dir or leads into it: what the launcher starts now, which
    # no step here deletes, whatever its receipt says (#934 review). A junction whose
    # target cannot be read could lead anywhere: true.
    param([string]$ToolLink, [string]$Dir)
    $kind = Get-PathKind $ToolLink
    if ($kind -eq 'link') { $to = Get-LinkTarget $ToolLink } elseif ($kind -eq 'dir') { $to = $ToolLink } else { return $false }
    $to = Get-FullDir $to
    $d = Get-FullDir $Dir
    if (-not $to -or -not $d) { return $true }
    return ($to -ieq $d) -or $to.StartsWith($d + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)
}
function Test-LockOwned {
    # The install lock under $VRoot still names this process: a run whose lock another
    # install took over switches nothing and deletes nothing.
    param([string]$VRoot)
    $owner = ''
    try { $owner = ([IO.File]::ReadAllText((Join-Path (Join-Path $VRoot '.lock') 'pid'))).Trim() } catch { $owner = '' }
    return $owner -eq [string]$PID
}
function Get-ResolvedDir {
    # $Dir with each junction or symbolic link on its way replaced by where it
    # points; '' when it is not a path or a link on the way cannot be read. uv's
    # trampoline starts python by its canonical path (ADR-0322 M4), so a session
    # names its version this way when %LOCALAPPDATA% or a folder under it is
    # reached through a junction (#934 review round 3).
    param([string]$Dir)
    $path = Get-FullDir $Dir
    $sep = [IO.Path]::DirectorySeparatorChar
    for ($hop = 0; $hop -lt 40; $hop++) {
        if (-not $path) { return '' }
        $root = [IO.Path]::GetPathRoot($path)
        $parts = @($path.Substring($root.Length).Split([char[]]@('\', '/'), [StringSplitOptions]::RemoveEmptyEntries))
        $at = $root.TrimEnd('\', '/')
        $linked = $false
        for ($i = 0; $i -lt $parts.Count; $i++) {
            $at = $at + $sep + $parts[$i]
            if ((Get-PathKind $at) -ne 'link') { continue }
            $target = Get-LinkTarget $at
            if (-not $target) { return '' }
            if (-not [IO.Path]::IsPathRooted($target)) { $target = [IO.Path]::Combine([IO.Path]::GetDirectoryName($at), $target) }
            $path = Get-FullDir ((@($target) + @($parts | Select-Object -Skip ($i + 1))) -join $sep)
            $linked = $true
            break
        }
        if (-not $linked) { return $path }
    }
    return ''
}
function Get-Holders {
    # The processes whose executable is under $Dir, as written or with the links on
    # its way resolved (Get-ResolvedDir), as 'pid path'. Throws when neither
    # Win32_Process nor Get-Process lists any process (this one is always there),
    # and every caller then counts $Dir as in use.
    param([string]$Dir)
    $sep = [IO.Path]::DirectorySeparatorChar
    $full = [IO.Path]::GetFullPath($Dir).TrimEnd('\', '/')
    $prefixes = @($full + $sep)
    $real = Get-ResolvedDir $full
    if ($real -and $real -ne $full) { $prefixes += ($real + $sep) }
    $found = @()
    $procs = $null
    try { $procs = @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop) } catch { $procs = $null }
    if ($null -eq $procs) {
        $listed = @(Get-Process -ErrorAction SilentlyContinue)
        if ($listed.Count -eq 0) { throw 'cannot list the processes' }
        $procs = @($listed | ForEach-Object {
            $exe = ''
            try { $exe = [string]$_.Path } catch { $exe = '' }
            [pscustomobject]@{ ProcessId = $_.Id; ExecutablePath = $exe }
        })
    }
    foreach ($p in $procs) {
        $exe = [string]$p.ExecutablePath
        if (-not $exe) { continue }
        foreach ($prefix in $prefixes) {
            if ($exe.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $found += ([string]$p.ProcessId + ' ' + $exe); break }
        }
    }
    return $found
}
function Test-Held {
    # $Dir has a process running from it, or the processes cannot be listed.
    param([string]$Dir)
    try { return (@(Get-Holders $Dir).Count -gt 0) } catch { return $true }
}
function Read-LockOwner {
    param([string]$Lock)
    try { return ([IO.File]::ReadAllText((Join-Path $Lock 'pid'))).Trim() } catch { return '' }
}
function Test-PidAlive {
    param([string]$Owner)
    if ($Owner -notmatch '^[0-9]+$') { return $false }
    return ($null -ne (Get-Process -Id ([int]$Owner) -ErrorAction SilentlyContinue))
}
function Enter-InstallLock {
    # '' when this process now holds $VRoot\.lock; else the pid of the live install
    # that holds it. A lock whose pid is gone is taken over: only while it still names
    # that owner, and given back when what was moved names a live one (two installs
    # that found one stale lock at once). Throws when $VRoot takes no lock at all
    # (read-only, full) instead of trying forever.
    param([string]$VRoot)
    New-Item -ItemType Directory -Path $VRoot -Force | Out-Null
    $lock = Join-Path $VRoot '.lock'
    $tries = 0
    $failed = 0
    while ($true) {
        $made = $false
        $why = ''
        try { New-Item -ItemType Directory -Path $lock -ErrorAction Stop | Out-Null; $made = $true } catch { $made = $false; $why = $_.Exception.Message }
        if ($made) {
            [IO.File]::WriteAllText((Join-Path $lock 'pid'), [string]$PID)
            return ''
        }
        if ((Get-PathKind $lock) -eq 'none') {
            # Not another install's lock: this directory takes none.
            $failed += 1
            if ($failed -ge 3) { throw "cannot create the install lock $lock`: $why" }
            continue
        }
        $owner = Read-LockOwner $lock
        if (Test-PidAlive $owner) { return $owner }
        if (-not $owner -and $tries -lt 3) {
            # Its owner may not have written its pid yet.
            $tries += 1
            Start-Sleep -Seconds 1
            continue
        }
        if ((Read-LockOwner $lock) -ne $owner) { continue }
        $stale = Join-Path $VRoot ('.lock-stale-' + $PID)
        $moved = $false
        try { [IO.Directory]::Move($lock, $stale); $moved = $true } catch { $moved = $false }
        if (-not $moved) {
            $failed += 1
            if ($failed -ge 3) { throw "cannot take over the install lock $lock" }
            Start-Sleep -Milliseconds 200
            continue
        }
        $was = Read-LockOwner $stale
        if ($was -ne $owner -and (Test-PidAlive $was)) {
            if ((Get-PathKind $lock) -eq 'none') { try { [IO.Directory]::Move($stale, $lock) } catch { $null = $_ } }
            return $was
        }
        Remove-Item -LiteralPath $stale -Recurse -Force -ErrorAction SilentlyContinue
    }
}
function Exit-InstallLock {
    # Only a lock that still names this process: one another install took over is its.
    param([string]$VRoot)
    $lock = Join-Path $VRoot '.lock'
    if ((Get-PathKind $lock) -eq 'dir' -and (Test-LockOwned $VRoot)) { Remove-Item -LiteralPath $lock -Recurse -Force -ErrorAction SilentlyContinue }
}
function Move-LegacyAside {
    # Move the pre-#934 tool directory $ToolLink beside uv's tool directory (same
    # volume, outside it, where `uv tool list` does not warn about it). '' when it
    # cannot be moved yet (a process opened something in it).
    param([string]$ToolLink, [string]$ParkRoot)
    $parked = Join-Path $ParkRoot ('.aelix-legacy-' + [DateTime]::UtcNow.ToString('yyyyMMddHHmmssfff') + '-' + $PID)
    for ($i = 0; $i -lt 10; $i++) {
        try { [IO.Directory]::Move($ToolLink, $parked); return $parked } catch { Start-Sleep -Milliseconds 500 }
    }
    return ''
}
function Remove-OldVersions {
    # Delete each version directory under $VRoot not named in $Keep, and each
    # pre-#934 tool directory moved aside under $ParkRoot, that uv's tool path
    # $ToolLink does not lead into and no process runs from; while this process
    # holds the lock.
    param([string]$VRoot, [string]$ParkRoot, [string[]]$Keep = @(), [string]$ToolLink)
    $dirs = @()
    if ((Get-PathKind $VRoot) -eq 'dir') {
        $dirs += @(Get-ChildItem -LiteralPath $VRoot -Directory -Force | Where-Object { -not $_.Name.StartsWith('.') -and $Keep -notcontains $_.Name })
    }
    if ((Get-PathKind $ParkRoot) -eq 'dir') {
        $dirs += @(Get-ChildItem -LiteralPath $ParkRoot -Directory -Force -Filter '.aelix-legacy-*')
    }
    foreach ($d in $dirs) {
        if ((Get-PathKind $d.FullName) -ne 'dir') { continue }
        if (Test-LinkLeadsInto $ToolLink $d.FullName) { continue }
        if (Test-Held $d.FullName) { continue }
        if (-not (Test-LockOwned $VRoot)) { return }
        try { Remove-Item -LiteralPath $d.FullName -Recurse -Force -ErrorAction Stop } catch { continue }
    }
}
function Start-SwitchWaiter {
    # The hidden waiter that switches once nothing runs from the pre-#934 directory.
    param([string]$Script, [string]$VRoot, [string]$ToolLink, [string]$ParkRoot)
    $path = Join-Path $VRoot '.waiter.ps1'
    [IO.File]::WriteAllText($path, $Script)
    # Each path in quotes, its trailing backslashes doubled: by the Windows rules for a
    # command line a backslash before a quote escapes it, so with UV_TOOL_DIR=D:\tools
    # the park root D:\ went as "D:\" and reached the waiter as D:" with the next path
    # glued on (#941; Start-Process under pwsh 7.6.5 on macOS, which
    # splits by those rules too). 2n backslashes before a quote read back as n.
    $quoted = @($path, $VRoot, $ToolLink, $ParkRoot) | ForEach-Object { '"' + ($_ -replace '(\\+)$', '$1$1') + '"' }
    $shell = Join-Path ([Environment]::GetFolderPath('System')) 'WindowsPowerShell\v1.0\powershell.exe'
    Start-Process -FilePath $shell -WindowStyle Hidden -ArgumentList (@('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File') + $quoted) | Out-Null
}
'@
    $waiterMain = @'
$VRoot = [string]$args[0]
$ToolLink = [string]$args[1]
$ParkRoot = [string]$args[2]
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# #934 (ADR-0322): an install found aelix running from the pre-#934 directory
# $ToolLink and left the new version beside it. Once nothing runs from that
# directory any more, move it aside and point a junction at the version
# $VRoot\.pending names, under the same lock an install takes.
$log = Join-Path $VRoot '.waiter.log'
$pending = Join-Path $VRoot '.pending'
function Write-WaiterLog { param([string]$Message) Add-Content -LiteralPath $log -Value ((Get-Date).ToString('s') + ' ' + $Message) }
$started = Get-Date
# A move of the old directory that fails (a process holds a file in it without
# running from it: a shell whose working directory is in it) is tried again after a
# pause that doubles up to a minute, with the lock let go meanwhile; one log line
# for each step of the pause, then one for every tenth failure (#934 review N4).
$pause = 0
$fails = 0
try {
    Write-WaiterLog "pid $PID waits until nothing runs from $ToolLink"
    while ($true) {
        if ($pause -gt 0) { Start-Sleep -Seconds $pause }
        if (-not (Test-Path -LiteralPath $pending)) { Write-WaiterLog 'no switch is pending any more'; exit 0 }
        if ((Get-PathKind $ToolLink) -ne 'dir') { Write-WaiterLog "$ToolLink is no longer a directory; an install switched it"; exit 0 }
        $delay = 2
        if (((Get-Date) - $started).TotalMinutes -gt 10) { $delay = 15 }
        if (Test-Held $ToolLink) { Start-Sleep -Seconds $delay; continue }
        $owner = Enter-InstallLock $VRoot
        if ($owner) { Start-Sleep -Seconds $delay; continue }
        try {
            if (-not (Test-Path -LiteralPath $pending)) { exit 0 }
            if ((Get-PathKind $ToolLink) -ne 'dir' -or (Test-Held $ToolLink)) { continue }
            $name = ([IO.File]::ReadAllText($pending)).Trim()
            $target = Join-Path (Join-Path $VRoot $name) 'aelix'
            if (-not (Test-Path -LiteralPath (Join-Path $target 'uv-receipt.toml'))) {
                Write-WaiterLog "the pending version $name is gone; nothing to switch to"
                Remove-Item -LiteralPath $pending -Force
                exit 1
            }
            $parked = Move-LegacyAside $ToolLink $ParkRoot
            if (-not $parked) {
                $fails += 1
                $next = [Math]::Min(60, [Math]::Max(2, $pause * 2))
                if ($next -ne $pause -or $fails % 10 -eq 0) { Write-WaiterLog "could not move $ToolLink aside (failure $fails); the next try in $next s" }
                $pause = $next
                continue
            }
            try {
                Set-ToolLink $ToolLink $target
            } catch {
                # Put the directory back where its launcher looks, and stop: the next
                # run of the install line tries again.
                [IO.Directory]::Move($parked, $ToolLink)
                throw
            }
            Remove-Item -LiteralPath $pending -Force
            Write-WaiterLog "switched: $ToolLink -> $target; the old directory moved to $parked"
            Remove-OldVersions $VRoot $ParkRoot @($name) -ToolLink $ToolLink
            Write-WaiterLog 'done'
            exit 0
        } finally {
            Exit-InstallLock $VRoot
        }
    }
} catch {
    Write-WaiterLog ('stopped: ' + $_)
    exit 1
}
'@
    . ([ScriptBlock]::Create($layoutSource))

    function Install-Aelix {
        # Into the new version directory, with its own launcher directory on PATH
        # for this call only (uv warns when its bin directory is not on PATH).
        # -Legacy: uv's default directories, for the launcher a first install needs.
        #
        # uv runs from the location the line runs in, as before #932, and takes the
        # constraints file by its full path, except where uv cannot read that path,
        # as in install.sh (#932's fix round): uv before 0.13.0 splits a
        # --constraints value at spaces (measured on 0.11.19 and 0.12.23; 0.13.0 and
        # 0.13.12 read it whole), and the temp directory is under a profile such as
        # C:\Users\Jane Doe. For that uv and such a $tmp ($uvCd, below) uv runs from
        # $tmp and takes the file by its name there (Codex review Y1), and the
        # relative paths uv would read against the line's location are made full
        # first, for this call only: $AelixPython when it names an interpreter by its
        # path (assigned here, it is this function's own copy, as install.sh's is its
        # subshell's), UV_PYTHON_INSTALL_DIR (verify N2: the interpreter went into $tmp,
        # which the cleanup removed after a "done"), and for -Legacy uv's tool
        # directories, set to what `uv tool dir` and `uv tool dir --bin` named from
        # the line's location (`uv tool dir --bin` prints a relative UV_TOOL_BIN_DIR as
        # it is; uv 0.11.19 and 0.13.12); the caller's UV_CONSTRAINT entries below.
        # `uv tool` reads no project configuration from its working directory or
        # above it (install.sh, Step 5a). A native program starts in the current
        # location (measured under pwsh 7.6.5: /bin/pwd after Push-Location printed
        # the pushed directory).
        param([string[]]$Extra = @(), [switch]$Legacy)
        $saved = @($env:UV_TOOL_DIR, $env:UV_TOOL_BIN_DIR, $env:PATH, $env:UV_PYTHON_INSTALL_DIR)
        try {
            if (-not $Legacy) {
                $env:UV_TOOL_DIR = $newRoot
                $env:UV_TOOL_BIN_DIR = Join-Path $newRoot 'bin'
                $env:PATH = (Join-Path $newRoot 'bin') + [IO.Path]::PathSeparator + $saved[2]
            } elseif ($uvCd) {
                $env:UV_TOOL_DIR = $toolDir
                $env:UV_TOOL_BIN_DIR = $binDir
            }
            if ($uvCd) {
                if ($AelixPython -match '[\\/]' -and -not [IO.Path]::IsPathRooted($AelixPython)) { $AelixPython = Join-Path $here $AelixPython }
                if ($env:UV_PYTHON_INSTALL_DIR -and -not [IO.Path]::IsPathRooted($env:UV_PYTHON_INSTALL_DIR)) { $env:UV_PYTHON_INSTALL_DIR = Join-Path $here $env:UV_PYTHON_INSTALL_DIR }
                Push-Location -LiteralPath $tmp
            }
            try {
                Invoke-Native {
                    & uv tool install --force --find-links $tmp @uvConstraints --python $AelixPython $target @Extra
                }
            } finally {
                if ($uvCd) { Pop-Location }
            }
        } finally {
            $env:UV_TOOL_DIR = $saved[0]
            $env:UV_TOOL_BIN_DIR = $saved[1]
            $env:PATH = $saved[2]
            $env:UV_PYTHON_INSTALL_DIR = $saved[3]
        }
    }
    # Every native program here is read by its $LASTEXITCODE. With pwsh 7.3+'s
    # $PSNativeCommandUseErrorActionPreference = $true, a non-zero exit under
    # ErrorActionPreference Stop raises first (Codex review round 2 S2: one extension uv
    # could not install stopped the update with aelix not updated). This function's
    # own copy is off, for the call it makes; the session's is left as it was.
    function Invoke-Native {
        param([scriptblock]$Command)
        $PSNativeCommandUseErrorActionPreference = $false
        & $Command
    }
    function Test-NonEmpty {
        param([string]$Path)
        (Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path).Length -gt 0)
    }
    function Read-Lines {
        param([string]$Path)
        if (-not (Test-Path -LiteralPath $Path)) { return @() }
        return @(Get-Content -LiteralPath $Path -Encoding UTF8)
    }
    function Write-Lines {
        param([string]$Path, [string[]]$Lines = @())
        [System.IO.File]::WriteAllText($Path, ((@($Lines) | ForEach-Object { "$_`n" }) -join ''))
    }
    # The release's own distributions at its version, for every install's
    # --constraints, as install.sh (#932): uv before 0.12 takes a pre-release only
    # for a requirement that names one, so a pre-release of aelix (whose metadata
    # pins its siblings) did not resolve once PyPI had a final release of each name.
    # The four names only, each when Step 4 verified a wheel of it at the release's
    # version (Codex review Y4): <name>==<version>, the name's underscores back to
    # hyphens; any other wheel adds no line.
    $constraintsFile = Join-Path $tmp 'constraints.txt'
    $constraintNames = @('aelix', 'aelix_agent_core', 'aelix_ai', 'aelix_coding_agent')
    Write-Lines $constraintsFile @($wheels | ForEach-Object { $f = $_ -split '-'; if ($f.Count -ge 2 -and $f[1] -ceq $version -and $constraintNames -ccontains $f[0]) { ($f[0] -replace '_', '-') + '==' + $version } })
    # uv's version, read once, as install.sh: `uv tool install` takes --constraints
    # from uv 0.5.6 on (verify F1, Codex review Y3). With an older uv, or one whose
    # version cannot be read, the line installs as it did before #932 and says so.
    # The file by its full path; by its name from $tmp only where a uv before 0.13.0
    # would split that path at a space ($uvCd, Install-Aelix above).
    # uv reads UV_CONSTRAINT only when no --constraints is given, so each of the
    # caller's entries goes on as one more, split at spaces as uv splits it, as
    # given, so uv reads a relative one against the line's location as it reads
    # UV_CONSTRAINT; where uv runs from $tmp a relative one is made a full path
    # against that location first (Codex review Y2).
    $uvVersionOut = ''
    try { $uvVersionOut = (Invoke-Native { & uv --version 2>$null } | Out-String) } catch { $uvVersionOut = '' }
    $uvVersion = [regex]::Match($uvVersionOut, '^\s*uv\s+([0-9]+)\.([0-9]+)\.([0-9]+)')
    $uvConstraints = @()
    $uvCd = $false
    $here = (Get-Location).ProviderPath
    if ($uvVersion.Success -and ([long]$uvVersion.Groups[1].Value -gt 0 -or [long]$uvVersion.Groups[2].Value -gt 5 -or ([long]$uvVersion.Groups[2].Value -eq 5 -and [long]$uvVersion.Groups[3].Value -ge 6))) {
        $uvCd = $constraintsFile.Contains(' ') -and [long]$uvVersion.Groups[1].Value -eq 0 -and [long]$uvVersion.Groups[2].Value -lt 13
        $uvConstraints = @('--constraints', $(if ($uvCd) { 'constraints.txt' } else { $constraintsFile }))
        foreach ($entry in @(([string]$env:UV_CONSTRAINT) -split ' ')) {
            if (-not $entry) { continue }
            if ($uvCd -and -not ([IO.Path]::IsPathRooted($entry) -or $entry -match '^[A-Za-z][A-Za-z0-9+.-]*://')) { $entry = Join-Path $here $entry }
            $uvConstraints += @('--constraints', $entry)
        }
    } elseif ($uvVersion.Success) {
        Write-Log "uv $($uvVersion.Groups[1].Value).$($uvVersion.Groups[2].Value).$($uvVersion.Groups[3].Value) has no --constraints for 'uv tool install' (uv 0.5.6 and later have it), so this installs as the line did before #932, and a pre-release of aelix may not resolve with it: 'uv self update', or the package manager that installed uv, gives a newer uv."
    } else {
        Write-Log "'uv --version' did not give a version, so this installs without --constraints, as the line did before #932, and a pre-release of aelix may not resolve: a uv from 0.5.6 on takes them ('uv self update')."
    }
    # uv could not build the new version. The interpreter hint only when no
    # interpreter inside the request is installed here (#934): it used to follow
    # every failure, os error 5 included, and point away from the cause.
    function Stop-InstallFailed {
        $ErrorActionPreference = 'Continue'
        [Console]::Error.WriteLine()  # on a line of its own: uv's last hint may not end its line
        $why = "uv tool install failed for '$target' (interpreter request: '$AelixPython'); uv's message is above."
        Invoke-Native { & uv python find $AelixPython 2>$null } | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $why += " No Python inside that request is installed here, and uv did not download one (managed downloads off with UV_PYTHON_DOWNLOADS=never, or no network): install one, or set AELIX_PYTHON -- but read Step 5 first: a release up to 0.1.0b2 pins openai<2.0, which dies mid-turn on 3.14 (#262)."
        }
        Stop-WithError "$why $(Get-Unchanged)"
    }
    $carryDir = Join-Path $tmp 'carry'
    New-Item -ItemType Directory -Path $carryDir -Force | Out-Null
    $carryPy = Join-Path $tmp 'carry.py'
    $carrySource = @'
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
'@
    [System.IO.File]::WriteAllText($carryPy, $carrySource)
    $withFile = Join-Path $carryDir 'with.txt'
    $restoreFile = Join-Path $carryDir 'restore.txt'
    $failedFile = Join-Path $carryDir 'failed.txt'
    $inFile = Join-Path $carryDir 'in.txt'
    # The extensions an environment's own files name, for when its python cannot
    # read them (aelix's own distributions left out): the project name and version
    # its METADATA gives, else the dist-info directory's, said to be that.
    function Get-ExtensionNamesFromFiles {
        param([string]$EnvDir)
        $site = Join-Path $EnvDir 'Lib\site-packages'
        $names = @()
        if (-not (Test-Path -LiteralPath $site)) { return $names }
        foreach ($info in @(Get-ChildItem -LiteralPath $site -Directory -Filter '*.dist-info' -ErrorAction SilentlyContinue)) {
            $ep = Join-Path $info.FullName 'entry_points.txt'
            if (-not (Test-Path -LiteralPath $ep)) { continue }
            if (-not (Select-String -LiteralPath $ep -Pattern '^\[aelix\.extensions\]' -Quiet)) { continue }
            $stem = $info.Name.Substring(0, $info.Name.Length - '.dist-info'.Length)
            if ($stem -match '^(aelix|aelix_ai|aelix_agent_core|aelix_coding_agent|aelix_server)-') { continue }
            $project = ''
            $release = ''
            try {
                foreach ($line in @(Get-Content -LiteralPath (Join-Path $info.FullName 'METADATA') -Encoding UTF8 -ErrorAction Stop)) {
                    if ($line -eq '') { break }
                    $m = [regex]::Match($line, '^Name:\s*(\S.*)$')
                    if (-not $project -and $m.Success) { $project = $m.Groups[1].Value.Trim() }
                    $m = [regex]::Match($line, '^Version:\s*(\S.*)$')
                    if (-not $release -and $m.Success) { $release = $m.Groups[1].Value.Trim() }
                }
            } catch {
                $project = ''
            }
            if ($project) { $names += ($project + ' ' + $release); continue }
            $cut = $stem.IndexOf('-')
            if ($cut -gt 0) { $shown = $stem.Substring(0, $cut) + ' ' + $stem.Substring($cut + 1) } else { $shown = $stem }
            $names += ($shown + ' (named from its directory: its METADATA cannot be read)')
        }
        return $names
    }
    # The line naming each requirement in a file as not carried.
    function Write-NotCarried {
        param([string]$Requirements)
        $all = @(Read-Lines $withFile)
        $msgs = @(Read-Lines $restoreFile)
        foreach ($line in @(Read-Lines $Requirements)) {
            $k = [Array]::IndexOf([string[]]$all, [string]$line)
            if ($k -ge 0) { Write-Host $msgs[$k] }
        }
    }
    # aelix is installed alone; add the carried requirements one at a time on top
    # of the ones that went in, and name each one uv cannot install with this
    # release. A failed build removes the environment (uv 0.11.19 and 0.13.10), so
    # when the last try failed, what went in is installed again.
    function Add-CarriedBack {
        $all = @(Read-Lines $withFile)
        # Why each is left out after uv could not install it with this release; its
        # command, where there is one, is one that can work, not the same source again.
        $fails = @(Read-Lines $failedFile | ForEach-Object { ([string]$_).Replace('@VERSION@', [string]$version) })
        $in = @()
        Write-Lines $inFile $in
        if ($all.Count -eq 1) {
            foreach ($m in $fails) { Write-Host $m }
            return
        }
        $tryFile = Join-Path $carryDir 'try.txt'
        $last = $true
        for ($i = 0; $i -lt $all.Count; $i++) {
            $try = @($in) + @($all[$i])
            Write-Lines $tryFile $try
            Install-Aelix -Extra @('--with-requirements', $tryFile)
            if ($LASTEXITCODE -eq 0) {
                $in = $try
                $last = $true
            } else {
                # On a line of its own: uv's last message may not end its line.
                [Console]::Error.WriteLine()
                Write-Host $fails[$i]
                $last = $false
            }
        }
        Write-Lines $inFile $in
        if ($last) { return }
        if ($in.Count -gt 0) {
            Install-Aelix -Extra @('--with-requirements', $inFile)
            if ($LASTEXITCODE -eq 0) { return }
        }
        Install-Aelix
        if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
        Write-NotCarried $inFile
        Write-Lines $inFile @()
    }

    # -- the layout this install starts from (#934) --
    $toolDir = (Invoke-Native { & uv tool dir } | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $toolDir) { Stop-WithError "'uv tool dir' failed, so this installer cannot tell where aelix is installed." }
    $binDir = (Invoke-Native { & uv tool dir --bin } | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $binDir) { Stop-WithError "'uv tool dir --bin' failed, so this installer cannot tell where the aelix launcher goes." }
    # A full path: `uv tool dir --bin` prints a relative UV_TOOL_BIN_DIR as it is
    # (measured on uv 0.11.19 and 0.13.12; `uv tool dir` prints a full path), and
    # Install-Aelix -Legacy hands it to uv where uv runs from $tmp (#932's fix round).
    $binDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($binDir)
    $toolLink = Join-Path $toolDir 'aelix'
    $parkRoot = Split-Path -Parent $toolDir
    $launcher = Join-Path $binDir 'aelix.exe'
    $localData = [string]$env:LOCALAPPDATA
    if (-not $localData) { Stop-WithError 'LOCALAPPDATA is not set, so there is no place to keep the aelix versions.' }
    # One spelling of the versions directory (a full path, no trailing separator),
    # which the comparisons below treat case-insensitively (#934 review).
    $vroot = Get-FullDir (Join-Path $localData 'aelix\versions')
    $pendingFile = Join-Path $vroot '.pending'
    # The environment aelix runs from now: the junction's target, or the real
    # directory an install before #934 made. One without a uv-receipt.toml is not
    # read as an aelix install (#934's failure left some half deleted); nothing here
    # deletes it either way (Test-LinkLeadsInto).
    function Read-CurrentLayout {
        $kind = Get-PathKind $toolLink
        $dir = $null
        $at = ''
        if ($kind -eq 'link') { $at = Get-LinkTarget $toolLink } elseif ($kind -eq 'dir') { $at = $toolLink }
        if ($at -and (Test-Path -LiteralPath (Join-Path $at 'uv-receipt.toml'))) { $dir = $at }
        $ver = ''
        if ($dir) {
            $info = @(Get-ChildItem -LiteralPath (Join-Path $dir 'Lib\site-packages') -Directory -Filter 'aelix-*.dist-info' -ErrorAction SilentlyContinue)
            if ($info.Count -gt 0) { $ver = $info[0].Name.Substring(6, $info[0].Name.Length - 6 - '.dist-info'.Length) }
        }
        return [pscustomobject]@{ Kind = $kind; Env = $dir; Version = $ver }
    }
    $layout = Read-CurrentLayout
    $toolKind = $layout.Kind
    $envDir = $layout.Env
    $curVersion = $layout.Version
    function Get-Unchanged {
        if ($curVersion) { return "aelix $curVersion is still installed and unchanged." }
        if ($envDir -or $toolKind -ne 'none') { return 'The aelix installed before is still installed and unchanged.' }
        return 'Nothing was installed.'
    }
    $owner = ''
    try { $owner = Enter-InstallLock $vroot } catch { Stop-WithError "$($_.Exception.Message). $(Get-Unchanged)" }
    if ($owner) {
        Stop-WithError "another aelix install is running (pid $owner); run this line again when it has finished (if none is, remove $vroot\.lock). $(Get-Unchanged)"
    }
    $lockHeld = $vroot
    # Read again under the lock: an install (or the waiter) that switched while this
    # one waited for the lock is the current one (#934 review).
    $layout = Read-CurrentLayout
    $toolKind = $layout.Kind
    $envDir = $layout.Env
    $curVersion = $layout.Version
    $newName = $version
    $k = 0
    # New-Item picks the name, so two installs never build in one directory.
    while ($true) {
        try { New-Item -ItemType Directory -Path (Join-Path $vroot $newName) -ErrorAction Stop | Out-Null; break } catch {
            if ((Get-PathKind (Join-Path $vroot $newName)) -eq 'none') { Stop-WithError "cannot create $(Join-Path $vroot $newName): $($_.Exception.Message). $(Get-Unchanged)" }
        }
        $k += 1
        $newName = "$version.$k"
    }
    $newRoot = Join-Path $vroot $newName
    $newEnv = Join-Path $newRoot 'aelix'
    Write-Log "installing into $newRoot; the aelix that runs now is not touched until the new one works."

    $carried = $false
    $unread = @()
    if ($envDir) {
        $envPython = Join-Path $envDir 'Scripts\python.exe'
        # A command printed for one left out names uv's tool path when it leads to
        # this environment: after the switch it leads to the new one.
        $shown = $envDir
        if ($toolKind -eq 'link') { $shown = $toolLink }
        Write-Log "reading what the current aelix environment holds ($envDir)..."
        $runs = $false
        try {
            # Not -c '': Windows PowerShell 5.1 (and pwsh's Legacy argument passing)
            # drops an empty argument, and Python then exits 2 on a healthy environment
            # (Codex review round 2 M2).
            Invoke-Native { & $envPython -I -c 'pass' 2>$null } | Out-Null
            $runs = ($LASTEXITCODE -eq 0)
        } catch {
            $runs = $false
        }
        if (-not $runs) {
            Write-Log "the current aelix environment's python does not run, so nothing in it can be carried over."
            $unread = @(Get-ExtensionNamesFromFiles $envDir)
        } else {
            $collected = 1
            try {
                Invoke-Native { & $envPython -I $carryPy collect $shown $carryDir }
                $collected = $LASTEXITCODE
            } catch {
                $collected = 1
            }
            if ($collected -eq 0) {
                $carried = Test-NonEmpty $withFile
            } else {
                Write-Log 'could not read the current aelix environment; nothing in it is carried over.'
                $unread = @(Get-ExtensionNamesFromFiles $envDir)
            }
        }
    }
    $newPython = Join-Path $newEnv 'Scripts\python.exe'
    $newAelix = Join-Path $newEnv 'Scripts\aelix.exe'
    if (-not $carried) {
        Install-Aelix
        if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
    } else {
        Copy-Item -LiteralPath $withFile -Destination $inFile -Force
        Install-Aelix -Extra @('--with-requirements', $inFile)
        if ($LASTEXITCODE -ne 0) {
            [Console]::Error.WriteLine()  # uv's last message may not end its line
            Write-Log 'the install with the carried requirements failed; installing aelix alone, then adding them back one at a time.'
            Install-Aelix
            if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
            Add-CarriedBack
        }
        if (Test-NonEmpty $inFile) {
            $check = 1
            try {
                Invoke-Native { & $newPython -I $carryPy check $carryDir $inFile }
                $check = $LASTEXITCODE
            } catch {
                $check = 1
            }
            $keptFile = Join-Path $carryDir 'kept.txt'
            if ($check -eq 3) {
                Write-Log 'reinstalling without what was taken out...'
                if (-not (Test-NonEmpty $keptFile)) {
                    Install-Aelix
                    if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
                    $carried = $false
                } else {
                    Install-Aelix -Extra @('--with-requirements', $keptFile)
                    if ($LASTEXITCODE -ne 0) {
                        [Console]::Error.WriteLine()
                        Write-Log 'that reinstall failed; installing aelix with nothing carried over.'
                        Install-Aelix
                        if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
                        Write-NotCarried $keptFile
                        $carried = $false
                    }
                }
            } elseif ($check -ne 0) {
                Write-Log "could not compare the carried extensions (exit $check); installing aelix with nothing carried over."
                Install-Aelix
                if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
                Write-NotCarried $inFile
                $carried = $false
            }
        } else {
            $carried = $false
        }
    }

    # -- the switch (#934) --
    # Only an environment whose own launcher exits 0 and prints the version it was
    # built for on stdout takes over; up to here nothing the current aelix runs
    # from changed.
    function Get-NewVersionOutput {
        # stdout and the exit code; stderr is not the answer (#934 review).
        $ErrorActionPreference = 'Continue'
        $out = ''
        $code = 0
        try {
            $out = (Invoke-Native { & $newAelix --version 2>$null } | Out-String).Trim()
            $code = $LASTEXITCODE
        } catch {
            $out = "($($_.Exception.Message))"
            $code = -1
        }
        return @($out, $code)
    }
    $got, $gotCode = Get-NewVersionOutput
    if ($gotCode -ne 0 -or $got -cne $version) {
        $said = "printed '$got'"
        if ($gotCode -ne 0) { $said = "exited $gotCode (stdout '$got')" }
        Stop-WithError "the new aelix in $newEnv $said for --version, not $version, so aelix was not switched to it. $(Get-Unchanged)"
    }
    if (-not (Test-LockOwned $vroot)) {
        Stop-WithError "another aelix install took over the install lock (pid $(Read-LockOwner (Join-Path $vroot '.lock'))) while this one built, so this one did not switch aelix. $(Get-Unchanged)"
    }
    $open = @()
    $listed = $true
    if ($envDir) { try { $open = @(Get-Holders $envDir) } catch { $listed = $false } }
    # Processes that cannot be listed count as running.
    $held = ($open.Count -gt 0) -or -not $listed
    $openText = "the $($open.Count) open aelix process(es)"
    if (-not $listed) { $openText = 'the open aelix processes (this installer could not list them)' }
    # A directory in the launcher's place, or a link to one, is not a launcher: the
    # branch below would take uv's tool path link down and run uv to make a launcher
    # where that directory is. The installed aelix is as it was, so the line stops
    # here, as install.sh does (#939); here, next to the branch, so one made while the
    # sessions were listed is seen too (Codex round 1). One read of the path decides
    # both this and the branch (verify round 2).
    $launcherKind = Get-PathKind $launcher
    if ($launcherKind -eq 'dir' -or ($launcherKind -eq 'link' -and [IO.Directory]::Exists($launcher))) {
        Stop-WithError "$launcher is a directory (or a link to one), so the aelix launcher cannot go there; move it out of the way and run this line again. $(Get-Unchanged)"
    }
    $hasLauncher = $launcherKind -eq 'file'
    $pendingNow = $false
    if ($toolKind -eq 'dir' -and $held -and $hasLauncher) {
        # The pre-#934 directory runs: the new version waits beside it.
        [IO.File]::WriteAllText($pendingFile, $newName)
        $switched = $true
        $pendingNow = $true
        Start-SwitchWaiter ($layoutSource + "`n" + $waiterMain) $vroot $toolLink $parkRoot
    } elseif ($toolKind -eq 'dir' -and $held) {
        Stop-WithError "there is no aelix launcher in $binDir, and $openText may still run from $toolLink. Close them and run this line again. $(Get-Unchanged)"
    } else {
        if (-not $hasLauncher) {
            # A launcher is made once, by uv, with the default directories; it
            # starts <uv tool dir>\aelix\Scripts\python.exe, the junction below.
            if ($toolKind -eq 'link') { [IO.Directory]::Delete($toolLink) }
            Write-Log 'making the aelix launcher (uv tool install with its default directories, once)...'
            Install-Aelix -Legacy
            if ($LASTEXITCODE -ne 0) { Stop-InstallFailed }
            $toolKind = Get-PathKind $toolLink
        }
        $parked = ''
        if ($toolKind -eq 'dir') {
            $parked = Move-LegacyAside $toolLink $parkRoot
            if (-not $parked) {
                Stop-WithError "could not move $toolLink aside to make the switch; a process may have a file in it open. Run this line again. $(Get-Unchanged)"
            }
        }
        $switching = $true
        try {
            Set-ToolLink $toolLink $newEnv
        } catch {
            $why = $_.Exception.Message
            # The launcher starts what is at $toolLink: put back what was there.
            if ($parked) { [IO.Directory]::Move($parked, $toolLink) }
            Stop-WithError "could not point $toolLink at $newEnv`: $why. $(Get-Unchanged)"
        }
        $switched = $true
        if (Test-Path -LiteralPath $pendingFile) { Remove-Item -LiteralPath $pendingFile -Force }
    }
    # After the switch, and only then (an earlier pass deleted old versions before
    # the build, against "nothing outside the new directory changes until the
    # switch"); it also takes away what a stopped install left half built.
    Remove-OldVersions $vroot $parkRoot @($newName) -ToolLink $toolLink
    if ($pendingNow) {
        Write-Log "aelix $version is installed beside ${curVersion}, and takes over when $openText running $curVersion have closed; until then 'aelix' still starts $curVersion, in a new window too. If Windows restarts first, the next run of this line makes the switch."
    } elseif ($open.Count -gt 0) {
        Write-Log "aelix $version is installed. $($open.Count) open aelix process(es) keep running $curVersion until you restart them."
    }
    if ($unread.Count -gt 0) {
        foreach ($name in $unread) {
            Write-Log "not carried: $name - the current environment could not be read"
        }
        $hasRestore = $false
        try {
            Invoke-Native { & $newAelix extension restore --help 2>$null } | Out-Null
            $hasRestore = ($LASTEXITCODE -eq 0)
        } catch {
            $hasRestore = $false
        }
        if ($hasRestore) {
            Write-Log "'aelix extension restore --all' puts back each one 'aelix extension install' recorded at a pin; the next interactive aelix start does it too."
        } else {
            Write-Log "aelix $version has no restore command: reinstall each with 'aelix extension install <the git URL, path or name you installed it from>'."
        }
    }

    # The carried extensions are what was installed before, but no aelix pin check
    # ran on them here (ADR-0321): the new aelix's own import-free verdict says
    # whether each binds on this release. It is printed; the update is kept. What the
    # new environment holds decides whether it runs, not what was carried (#936): an
    # extension `check` took out, or one left out when an install failed, comes back
    # when something installed requires it (the release, another extension, a receipt
    # requirement). `final` names each one that did and lists every extension there;
    # when it cannot, the verify runs anyway. Nothing here stops an install that has
    # switched (Codex round 1: a kept.txt gone before the copy exited 1).
    $extFile = Join-Path $carryDir 'extensions.txt'
    $presentFile = Join-Path $carryDir 'present.txt'
    $finalCarried = Join-Path $carryDir 'final-carried.txt'
    $final = 0
    try {
        if ($carried) {
            Copy-Item -LiteralPath (Join-Path $carryDir 'kept.txt') -Destination $finalCarried -Force
        } else {
            Write-Lines $finalCarried @()
        }
    } catch {
        $final = 1
    }
    if ($final -eq 0) {
        try {
            Invoke-Native { & $newPython -I $carryPy final $carryDir $finalCarried }
            $final = $LASTEXITCODE
        } catch {
            $final = 1
        }
    }
    $present = @()
    if ($final -eq 0) {
        try {
            if (Test-Path -LiteralPath $presentFile -PathType Leaf) {
                $present = @(Read-Lines $presentFile | Where-Object { $_ })
            }
        } catch {
            $final = 1
            $present = @()
        }
    }
    # A list of the carried ones that cannot be read (a directory there, no access)
    # names none, as install.sh's does, and the verify takes every extension there.
    $named = $false
    $carriedNames = @()
    if ($carried) {
        try {
            $named = Test-NonEmpty $extFile
            if ($named) { $carriedNames = @(Read-Lines $extFile) }
        } catch {
            $named = $true
            $final = 1
        }
    }
    $verifyAll = 'every carried extension'
    if ($named) {
        Write-Log "carried over: $($carriedNames -join ', '). Checking them with the new aelix:"
        # The verify takes every extension there: one there that was not carried, or a
        # list that could not be made, and the verdict is not about the carried ones only.
        if ($final -ne 0 -or @($present | Where-Object { $carriedNames -cnotcontains $_ }).Count -gt 0) {
            $verifyAll = 'every extension in the new environment'
        }
    } elseif ($final -ne 0) {
        Write-Log "could not list the extensions in the new environment (exit $final). Checking them with the new aelix:"
        $verifyAll = 'every extension in the new environment'
    } elseif ($present.Count -gt 0) {
        Write-Log "the new environment has extensions this install did not carry over: $($present -join ', '). Checking them with the new aelix:"
        $verifyAll = 'every extension in the new environment'
    } else {
        $verifyAll = ''
    }
    if ($verifyAll) {
        $verify = 2
        try {
            Invoke-Native { & $newAelix extension verify }
            $verify = $LASTEXITCODE
        } catch {
            $verify = 2
        }
        if ($verify -eq 0) {
            Write-Log "$verifyAll binds on aelix $version."
        } elseif ($verify -eq 1) {
            Write-Log "an extension above does not bind on aelix $version. The update is kept, and aelix leaves out what does not bind; 'aelix extension remove <name>' removes one."
        } else {
            Write-Log "'aelix extension verify' exited $verify; run it again after the install to see each extension's verdict."
        }
    }

    # -- Step 6: post-install smoke + PATH hint ------------------------------
    # The smoke runs the launcher in uv's tool bin (with a switch pending, it still
    # starts the version before), not the first 'aelix' this session finds. With an
    # activated virtual environment, a pip or pipx install, or an older copy in a
    # directory ahead of uv's tool bin, the line printed that one's version, then
    # "done. 'aelix' is on your PATH.", and 'aelix' in this session kept starting it
    # (#937). What 'aelix' resolves to is the launcher when it is the launcher's file
    # name in uv's tool bin, the directory compared as written and with its junctions
    # and links resolved, case-insensitively: an aelix.ps1, .cmd or .bat beside it
    # that PowerShell finds first is not. The activated environment is the one whose
    # Scripts (bin, for an MSYS Python) is the directory it was found in: that is the
    # PATH entry 'deactivate' takes away. Nothing here stops an install that
    # succeeded: a launcher or a uv that cannot start is said and passed over.
    $smokeError = ''
    try {
        Invoke-Native { & $launcher --version }
        if ($LASTEXITCODE -ne 0) { $smokeError = 'returned non-zero' }
    } catch {
        $smokeError = "could not start: $(@(([string]$_.Exception.Message) -split "`r?`n")[0])"
    }
    if ($smokeError) {
        Write-Log "installed, but '$launcher --version' $smokeError."
    }
    function Test-SameDir {
        # True when $A and $B are one directory, compared as written and with the
        # links on the way resolved, case-insensitively; never for '' or a path
        # whose links cannot be read.
        param([string]$A, [string]$B)
        foreach ($pair in @(@((Get-FullDir $A), (Get-FullDir $B)), @((Get-ResolvedDir $A), (Get-ResolvedDir $B)))) {
            if ($pair[0] -and $pair[1] -and [string]::Equals($pair[0], $pair[1], [StringComparison]::OrdinalIgnoreCase)) { return $true }
        }
        return $false
    }
    # 'found': the launcher, another (a file, or a PowerShell alias or function),
    # or nothing. A lookup that cannot be made is passed over as nothing found.
    $found = 'nothing'
    $first = $null
    $firstPath = ''
    $firstDir = ''
    try {
        $first = @(Get-Command aelix -ErrorAction SilentlyContinue) | Select-Object -First 1
        if ($null -ne $first -and @('Application', 'ExternalScript') -contains [string]$first.CommandType) {
            $firstPath = [string]$first.Path
            $firstDir = Split-Path -Parent $firstPath
        }
        if ($firstPath -and [string]::Equals((Split-Path -Leaf $firstPath), (Split-Path -Leaf $launcher), [StringComparison]::OrdinalIgnoreCase) -and (Test-SameDir $firstDir $binDir)) {
            $found = 'launcher'
        } elseif ($null -ne $first) {
            $found = 'another'
        }
    } catch {
        $found = 'nothing'
    }
    if ($found -eq 'launcher') {
        Write-Log "done. 'aelix' is on your PATH."
    } elseif ($found -eq 'another') {
        $where = "the $($first.CommandType) '$($first.Name)'"
        if ($firstPath) { $where = $firstPath }
        Write-Log "installed, but this session finds another aelix first: $where. 'aelix' here starts that one, not the launcher in $binDir."
        $venv = ([string]$env:VIRTUAL_ENV).TrimEnd('\', '/')
        $sep = [IO.Path]::DirectorySeparatorChar
        if (-not $firstPath) {
            Write-Log "a PowerShell $($first.CommandType) comes before any program on PATH: remove it (your profile may define it), or start $launcher."
        } elseif ($venv -and ((Test-SameDir $firstDir ($venv + $sep + 'Scripts')) -or (Test-SameDir $firstDir ($venv + $sep + 'bin')))) {
            Write-Log "it is in the active virtual environment ($env:VIRTUAL_ENV): run 'deactivate', or start $launcher."
        } elseif (Test-SameDir $firstDir $binDir) {
            Write-Log "remove it; until then, start $launcher."
        } else {
            Write-Log "remove it, or put $binDir ahead of $firstDir in PATH; until then, start $launcher."
        }
    } else {
        # Same as install.sh step 6: the launcher is in uv's tool bin but this
        # session cannot see it. Run `uv tool update-shell` now (it appends the
        # tool bin to the user PATH, idempotently) instead of asking the user
        # to; it cannot fix THIS session, hence the "new terminal" line.
        Write-Log "installed. The 'aelix' launcher is in uv's tool bin (usually ~\.local\bin), which is not on this session's PATH."
        $updated = $false
        try {
            Invoke-Native { & uv tool update-shell }
            $updated = ($LASTEXITCODE -eq 0)
        } catch {
            $updated = $false
        }
        if ($updated) {
            Write-Log "PATH updated for future sessions. Open a new terminal and run: aelix --version"
        } else {
            Write-Log "'uv tool update-shell' failed; add uv's tool bin to PATH by hand (uv tool dir --bin) and re-run: aelix --version"
        }
    }
}
finally {
    # Once this run has begun moving the junction, never a directory it already
    # leads into: the switch can be made before $switched is set. A junction that
    # led there before this run (left dangling, then this version pinned) does not
    # keep a build the version check rejected (#934 review round 2).
    if ($newRoot -and -not $switched -and (-not $switching -or -not (Test-LinkLeadsInto $toolLink $newRoot))) { Remove-Item -LiteralPath $newRoot -Recurse -Force -ErrorAction SilentlyContinue }
    if ($lockHeld) { Exit-InstallLock $lockHeld }
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
