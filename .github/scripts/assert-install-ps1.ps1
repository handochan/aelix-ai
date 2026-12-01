# Post-conditions for install.ps1 (#106), asserted from a SEPARATE step so the
# install step stays byte-identical to the documented one-liner.
#
# Scope discipline: only what install.ps1 itself promises. It does not promise
# that aelix runs a turn, that the TUI draws, or that PATH survives a logout --
# see README.md "Platform support" for what is still unverified on Windows.
#
# ASCII only, for install.ps1's reason and on the same host: the `powershell`
# leg is Windows PowerShell 5.1, which parses a BOM-less .ps1 as the ANSI code
# page and there turns a UTF-8 em dash into a character its tokenizer reads as
# a double quote. See install.ps1's header for the run that proved it.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# This is a NEW process; install.ps1 Step 0's `SecurityProtocol` TLS 1.2 opt-in did not survive it, and
# Windows PowerShell 5.1 can still default to TLS 1.0, which GitHub refuses.
[Net.ServicePointManager]::SecurityProtocol =
    [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Assert-Fail {
    param([string]$Message)
    Write-Host "::error::install.ps1 e2e: $Message"
    exit 1
}

# -- The expected version, resolved INDEPENDENTLY of the script ---------------
# install.ps1 resolves the tag with Invoke-RestMethod and parses SHA256SUMS with
# its own regex. This resolves the same two facts through `gh api --jq`, so a
# wrong tag or a wrong wheel on either side surfaces as a DISAGREEMENT rather
# than as two copies of one bug.
#
# The repo is hard-coded rather than ${{ github.repository }}: the install step
# leaves AELIX_REPO unset on purpose, so the script used its own default
# `handochan/aelix-ai`. On a fork, github.repository is the fork and would make
# this assertion compare two different releases.
$repo = 'handochan/aelix-ai'

# E2E_EXPECT_TAG (#278): the tag a pass pinned with AELIX_VERSION, in which case
# install.ps1 skipped the API (Step 3). Unset means the newest release.
if ($env:E2E_EXPECT_TAG) {
    $tag = $env:E2E_EXPECT_TAG
} else {
    $tag = (& gh api "repos/$repo/releases" --jq '.[0].tag_name' | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $tag) {
        Assert-Fail "could not resolve the newest release tag for '$repo' (gh exit $LASTEXITCODE)."
    }
}

# -OutFile, not .Content. GitHub serves release assets as
# application/octet-stream, so PowerShell will not decode the body: .Content
# comes back as a byte[] on BOTH hosts, [regex]::Match stringifies that to
# "System.Byte[]", and the anchor below then matches nothing. That is how this
# script failed in run 33864409925 (jobs 100995864248 pwsh, 100995864418
# Windows PowerShell 5.1) on a run where install.ps1 itself had already
# finished green -- the same content-type trap that broke install.ps1's uv
# bootstrap one run earlier. -OutFile sidesteps the content type entirely,
# which is why install.ps1's Get-File fetches this same file the same way.
$sumsFile = Join-Path ([System.IO.Path]::GetTempPath()) `
    ("aelix-e2e-sums-" + [Guid]::NewGuid().ToString('N'))
Invoke-WebRequest -UseBasicParsing -OutFile $sumsFile `
    -Uri "https://github.com/$repo/releases/download/$tag/SHA256SUMS"
$sums = Get-Content -Raw -LiteralPath $sumsFile
# Named aelix-e2e-sums-*, not aelix-install-*: the temp-dir assertion at the
# bottom of this file would otherwise be asserting against our own litter.
Remove-Item -LiteralPath $sumsFile -Force -ErrorAction SilentlyContinue
# Same anchor install.ps1 Step 5 uses (the `^aelix-([^-]+)-py3-none-any\.whl$`
# match): the meta-package is the only `aelix-` entry,
# its siblings escape the hyphen to an underscore (aelix_ai-, aelix_agent_core-,
# aelix_coding_agent-), and a PEP 440 version can never contain a hyphen.
$m = [regex]::Match($sums, '(?m)^\s*[0-9a-fA-F]{64}\s+\*?aelix-([^-\s]+)-py3-none-any\.whl\s*$')
if (-not $m.Success) {
    Assert-Fail "no 'aelix-<version>-py3-none-any.whl' entry in SHA256SUMS for '$tag'."
}
$expected = $m.Groups[1].Value
Write-Host "expected version (from $tag SHA256SUMS): $expected"

# The default interpreter request install.ps1 owes THIS release (#278,
# ADR-0265). 0.1.0 and later pin openai>=2.7.2 and run on 3.14; the two
# releases published before #278, v0.1.0-beta.1 and v0.1.0-beta.2, pin
# openai<2.0, which dies mid-turn on 3.14 (#262), and keep the older range.
# Named here rather than compared the way install.ps1 compares versions, so a
# wrong comparison there surfaces as a disagreement. The ranges are the same
# two values as install.ps1's $PySupported / $PyBeforeB3;
# tests/packaging_gate/test_install_ps1_parity.py holds all of them together.
if ($expected -ceq '0.1.0b1' -or $expected -ceq '0.1.0b2') {
    $pyRequest = '>=3.11,<3.14'
    $pyFloor = 11
    $pyCeiling = 13
    $pyWhy = "on 3.14 the openai<2.0 that $expected pins dies mid-turn (#262, #263)"
} else {
    $pyRequest = '>=3.11,<3.15'
    $pyFloor = 11
    $pyCeiling = 14
    $pyWhy = 'no CI leg has executed an interpreter outside it (#278)'
}
Write-Host "default interpreter request for ${expected}: $pyRequest"

# -- (1) The launcher is where Step 6 says it is ------------------------------
$binDir = (& uv tool dir --bin | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not $binDir) {
    Assert-Fail "'uv tool dir --bin' failed (exit $LASTEXITCODE)."
}
$launcher = Join-Path $binDir 'aelix.exe'
if (-not (Test-Path -LiteralPath $launcher)) {
    Assert-Fail "no launcher at '$launcher' (uv tool bin = '$binDir'). install.ps1 Step 6 promises it lands there."
}

# `aelix` on PATH in a LATER step is not free: it works only because the Astral
# installer appends its install dir to $env:GITHUB_PATH (uv install.ps1 0.12.9,
# Add-Ci-Path). Assert it, and assert it resolves to the launcher above rather
# than to some other aelix.
$onPath = Get-Command aelix -ErrorAction SilentlyContinue
if (-not $onPath) {
    Assert-Fail "'aelix' is not on PATH in this step; uv's bin dir ('$binDir') did not reach GITHUB_PATH."
}
$resolved = (Resolve-Path -LiteralPath $onPath.Source).Path
$expectedPath = (Resolve-Path -LiteralPath $launcher).Path
if ($resolved -ine $expectedPath) {
    Assert-Fail "'aelix' resolves to '$resolved', not the uv tool launcher '$expectedPath'."
}
Write-Host "launcher: $expectedPath"

# -- (L) The layout #934 promises (ADR-0322) ----------------------------------
# install.ps1 builds each release in a directory of its own under
# %LOCALAPPDATA%\aelix\versions and never rewrites the launcher above once it
# exists (a running one cannot be replaced, WinError 32). The launcher starts
# <uv tool dir>\aelix\Scripts\python.exe, and that path is a junction to the
# version that runs. E2E_EXPECT_PENDING: a session of the install made before
# #934 ran during this pass, so the junction is not there yet - that directory
# is still real, and $vroot\.pending names the version that takes over when the
# session closes. The environment every check below reads is found the same way.
$toolDir = (& uv tool dir | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not $toolDir) {
    Assert-Fail "'uv tool dir' failed (exit $LASTEXITCODE)."
}
$toolLink = Join-Path $toolDir 'aelix'
$vroot = Join-Path $env:LOCALAPPDATA 'aelix\versions'
$attrs = [IO.File]::GetAttributes($toolLink)
if ($env:E2E_EXPECT_PENDING) {
    if ($attrs -band [IO.FileAttributes]::ReparsePoint) {
        Assert-Fail "'$toolLink' is already a junction; this pass expected the switch to wait for the open session."
    }
    $pendingName = ([IO.File]::ReadAllText((Join-Path $vroot '.pending'))).Trim()
    if (-not (Test-Path -LiteralPath (Join-Path $vroot "$pendingName\aelix\uv-receipt.toml"))) {
        Assert-Fail "'$vroot\.pending' names '$pendingName', which holds no uv environment."
    }
    $envDir = $toolLink
    Write-Host "layout: switch pending to $vroot\$pendingName; '$toolLink' is still the directory the open session runs from"
} else {
    if (-not ($attrs -band [IO.FileAttributes]::ReparsePoint)) {
        Assert-Fail "'$toolLink' is not a junction; install.ps1 makes it one, pointing into '$vroot' (#934)."
    }
    $item = Get-Item -LiteralPath $toolLink -Force
    $envDir = [string](@($item.Target) | Where-Object { $_ } | Select-Object -First 1)
    if ($envDir.StartsWith('\??\')) { $envDir = $envDir.Substring(4) }
    $vrootFull = [IO.Path]::GetFullPath($vroot).TrimEnd('\') + '\'
    if (-not $envDir.StartsWith($vrootFull, [StringComparison]::OrdinalIgnoreCase) -or (Split-Path -Leaf $envDir) -ne 'aelix') {
        Assert-Fail "the junction '$toolLink' points at '$envDir', not at a version directory under '$vroot' (#934)."
    }
    Write-Host "layout: $toolLink -> $envDir"
}

# -- (2) --version is the version the VERIFIED manifest named -----------------
# The version pin in install.ps1 Step 5 (`==$version` in `$target`) is the
# whole point of Step 4's checksum gate: only
# the checksum-verified wheel can satisfy `==$version`. If what got installed
# reports a different version, a PyPI candidate outranked the local wheels and
# the gate verified artifacts the install discarded.
#
# `aelix --version` prints the bare PEP 440 string and nothing else -- the
# released 0.1.0b1 build does `print(VERSION)` (cli/entry.py at v0.1.0-beta.1),
# so exact equality is assertable, not a substring match.
$actual = (& aelix --version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    Assert-Fail "'aelix --version' exited $LASTEXITCODE. Output: $actual"
}
if ($actual -cne $expected) {
    Assert-Fail "'aelix --version' printed '$actual'; SHA256SUMS for '$tag' named '$expected'."
}
Write-Host "aelix --version == $actual"

# uv's own record of what it installed, as a second witness to the pin: the
# receipt of the environment the launcher runs. Not `uv tool list`, which lists
# no tool whose directory is a junction (uv 0.13.10, ADR-0322).
$receiptPath = Join-Path $envDir 'uv-receipt.toml'
$receiptText = Get-Content -Raw -LiteralPath $receiptPath
if ($receiptText -notmatch ('\{ name = "aelix",[^}]*specifier = "==' + [regex]::Escape($expected) + '"')) {
    Assert-Fail "the uv receipt '$receiptPath' does not pin aelix ==$expected`:`n$receiptText"
}

# -- (3) The interpreter is one CI has actually executed ----------------------
# install.ps1 Step 5 passes `--python $AelixPython` (default: $pyRequest above,
# chosen from the release), because `uv tool install` otherwise resolves an
# interpreter fresh and takes the NEWEST one on the box. Measured on a dev
# machine carrying 3.11 through 3.14, the unflagged command built the
# environment on 3.14.5, where a release up to 0.1.0b2 - pinned to
# `openai<2.0` - raises "'typing.Union' object has no attribute
# '__discriminator__'" in the middle of a turn (#262, #263).
#
# That is a post-condition now, so it is asserted HERE -- on the one host this
# repo cannot execute the script on locally. tests/packaging_gate/ proves the
# FLAG is in the text; only this proves the flag did something.
#
# pyvenv.cfg rather than running python.exe: the value uv wrote IS the fact
# being asserted, and reading it cannot be confused by a PATH surprise.
$cfg = Join-Path $envDir 'pyvenv.cfg'
if (-not (Test-Path -LiteralPath $cfg)) {
    Assert-Fail "no pyvenv.cfg at '$cfg'; cannot tell which interpreter the tool environment was built on."
}
$cfgText = Get-Content -Raw -LiteralPath $cfg
$vm = [regex]::Match($cfgText, '(?m)^\s*version_info\s*=\s*([0-9]+)\.([0-9]+)')
if (-not $vm.Success) {
    Assert-Fail "no parseable 'version_info' in '$cfg':`n$cfgText"
}
$pyMajor = [int]$vm.Groups[1].Value
$pyMinor = [int]$vm.Groups[2].Value
if ($pyMajor -ne 3 -or $pyMinor -lt $pyFloor -or $pyMinor -gt $pyCeiling) {
    Assert-Fail "the tool environment is on Python $pyMajor.$pyMinor; install.ps1 Step 5 requests '$pyRequest' by default for $expected, and outside that range $pyWhy."
}
Write-Host "tool interpreter: Python $pyMajor.$pyMinor (inside $pyRequest)"

# -- (5) The extension installed before this pass was carried over (#926) ----
# E2E_EXPECT_EXTENSION names a distribution the job installed with `aelix
# extension install` before this pass. install.ps1 reads the old environment
# before `uv tool install --force` and hands what it holds to the reinstall as
# --with-requirements: the new aelix still discovers it, and the new receipt
# names it, which is what lets every later `uv tool` operation keep it.
$expectExt = $env:E2E_EXPECT_EXTENSION
# Continue, not Stop, around a native command whose stderr is merged: Windows
# PowerShell 5.1 turns each stderr line into an error record, and under Stop the
# first one (uv reports progress on stderr) ends the script.
function Test-ExtensionListed {
    $ErrorActionPreference = 'Continue'
    $listed = (& aelix extension list 2>&1 | Out-String)
    return ($listed -match ('\[' + [regex]::Escape($expectExt) + ' '))
}
if ($expectExt) {
    if (-not (Test-ExtensionListed)) {
        Assert-Fail "'aelix extension list' does not show $expectExt after the re-run; install.ps1 did not carry it: $(& aelix extension list | Out-String)"
    }
    $receiptText = Get-Content -Raw -LiteralPath $receiptPath
    if ($receiptText -notmatch ('name = "' + [regex]::Escape($expectExt) + '"')) {
        Assert-Fail "the new receipt does not name $expectExt, so a later uv tool operation would drop it:`n$receiptText"
    }
    Write-Host "extension carried over: $expectExt (discovered, and in the receipt)"
}

# -- (6) `uv tool upgrade aelix` keeps it (#926) ------------------------------
# Every `uv tool` operation syncs the environment to the receipt, so this is the
# receipt entry doing its job. The receipt also records install.ps1's
# --find-links directory, which install.ps1 deleted; with it missing the upgrade
# exits before it syncs anything (RELEASING.md, #383's U2), which would keep the
# extension for the wrong reason. It is made again, empty, and removed after.
if ($expectExt -and $env:E2E_EXPECT_UPGRADE_KEEPS) {
    $receiptText = Get-Content -Raw -LiteralPath $receiptPath
    $lm = [regex]::Match($receiptText, '(?m)^find-links\s*=\s*\["file:///([^"]*)"')
    $made = $null
    if ($lm.Success) {
        $linksDir = [Uri]::UnescapeDataString($lm.Groups[1].Value)
        if (-not (Test-Path -LiteralPath $linksDir)) {
            New-Item -ItemType Directory -Path $linksDir -Force | Out-Null
            $made = $linksDir
        }
    }
    $ErrorActionPreference = 'Continue'
    $upgradeOut = (& uv tool upgrade aelix 2>&1 | Out-String)
    $upgradeCode = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($made) { Remove-Item -LiteralPath $made -Recurse -Force -ErrorAction SilentlyContinue }
    if ($upgradeCode -ne 0) {
        Assert-Fail "'uv tool upgrade aelix' exited $upgradeCode`: $upgradeOut"
    }
    if (-not (Test-ExtensionListed)) {
        Assert-Fail "'uv tool upgrade aelix' removed $expectExt`: $upgradeOut"
    }
    Write-Host "uv tool upgrade aelix kept $expectExt ($($upgradeOut.Trim()))"
}

# -- (4) The temp dir was cleaned ---------------------------------------------
# install.ps1 creates `aelix-install-<guid>` under GetTempPath() before Step 1,
# and the `finally { Remove-Item ... }` block removes it. This is the ONLY assertion that proves the
# finally still runs when the whole file is Invoke-Expression'd -- the same call
# as the script so TEMP/TMP resolution cannot diverge.
$tempRoot = [System.IO.Path]::GetTempPath()
$leftovers = @(Get-ChildItem -LiteralPath $tempRoot -Filter 'aelix-install-*' `
    -Directory -ErrorAction SilentlyContinue)
if ($leftovers.Count -ne 0) {
    Assert-Fail "install.ps1 left $($leftovers.Count) download dir(s) under '$tempRoot': $(($leftovers | ForEach-Object { $_.FullName }) -join ', ')"
}
Write-Host "temp dir cleaned under $tempRoot"

Write-Host "install.ps1 e2e: all post-conditions hold."
