<#
.SYNOPSIS
Windows installer for the Procedura MCP server (counterpart of install-mcp.sh).

.DESCRIPTION
Detects Bun, OpenSCAD (Manifold snapshot), Blender and a Python venv in
.procedura\venv, installs what is missing with winget/uv, runs "bun install"
and then mcp\setup.py to register the MCP server for Codex and/or Claude Code.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\install-mcp.ps1 -Agent claude
scripts\install-mcp.ps1 -DryRun            # show what would run, change nothing
scripts\install-mcp.ps1 -NoDeps            # only detect tools, then run setup
scripts\install-mcp.ps1 -Check             # verify configuration, write nothing
scripts\install-mcp.ps1 -OpenScad C:\path\openscad.exe -Blender C:\path\blender.exe
#>
[CmdletBinding()]
param(
    [ValidateSet('codex', 'claude', 'both')]
    [string]$Agent = 'both',
    [switch]$NoDeps,
    [switch]$Check,
    [switch]$DryRun,
    [string]$OpenScad = '',
    [string]$Blender = ''
)

$ErrorActionPreference = 'Stop'

$Repo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path -LiteralPath (Join-Path $Repo 'mcp\setup.py'))) {
    throw "Not a Procedura checkout: $Repo"
}
$Procedura = Join-Path $Repo '.procedura'
$VenvDir = Join-Path $Procedura 'venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$CanInstall = (-not $NoDeps) -and (-not $DryRun) -and (-not $Check)

function Write-Step([string]$Text) { Write-Host "==> $Text" }

# Run a native command, capture stdout+stderr as text, and return @{Code; Text}.
# Native stderr must not become a terminating error in Windows PowerShell 5.1.
function Invoke-Capture([string]$Exe, [string[]]$Arguments) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } |
            Where-Object { $_ -ne 'System.Management.Automation.RemoteException' }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    return @{ Code = $code; Text = ($lines -join "`n") }
}

# Run a native command visibly (or print it under -DryRun) and fail on a non-zero exit.
function Invoke-Step([string]$Exe, [string[]]$Arguments) {
    $shown = ($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    if ($DryRun) {
        Write-Host "[dry-run] $Exe $shown"
        return
    }
    Write-Host "> $Exe $shown"
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    if ($code -ne 0) { throw "Command failed with exit code ${code}: $Exe $shown" }
}

function Update-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($machine, $user) | Where-Object { $_ }) -join ';'
}

function Find-OnPath([string]$Name) {
    $cmd = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    return $null
}

function Install-Winget([string]$Id) {
    if (-not $DryRun -and -not (Find-OnPath 'winget')) {
        throw "winget is not available. Install '$Id' manually or pass the tool path explicitly."
    }
    Invoke-Step 'winget' @('install', '--id', $Id, '-e', '--accept-source-agreements', '--accept-package-agreements')
    if (-not $DryRun) { Update-SessionPath }
}

# ---- Bun ----
function Find-Bun {
    $p = Find-OnPath 'bun'
    if ($p) { return $p }
    $p = Join-Path $HOME '.bun\bin\bun.exe'
    if (Test-Path -LiteralPath $p) { return $p }
    return $null
}

# ---- OpenSCAD ----
function Test-OpenScadManifold([string]$Path) {
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { return $false }
    $r = Invoke-Capture $Path @('--help')
    return ($r.Text -match '--backend')
}

function Find-OpenScad {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($OpenScad) { $candidates.Add($OpenScad) }
    $local = Join-Path $Procedura 'openscad'
    if (Test-Path -LiteralPath $local) {
        Get-ChildItem -LiteralPath $local -Recurse -Filter 'openscad.exe' -ErrorAction SilentlyContinue |
            ForEach-Object { $candidates.Add($_.FullName) }
    }
    $candidates.Add('C:\Program Files\OpenSCAD (Nightly)\openscad.exe')
    $onPath = Find-OnPath 'openscad'
    if ($onPath) { $candidates.Add($onPath) }
    $rejected = $null
    foreach ($c in $candidates) {
        if (-not (Test-Path -LiteralPath $c)) { continue }
        if (Test-OpenScadManifold $c) { return $c }
        if (-not $rejected) { $rejected = $c }
    }
    if ($OpenScad -and -not (Test-Path -LiteralPath $OpenScad)) { throw "-OpenScad path not found: $OpenScad" }
    if ($rejected) {
        Write-Warning ("OpenSCAD at '$rejected' has no Manifold backend (--backend missing). " +
            'It looks like the 2021 stable build; Procedura needs a 2025+ snapshot (winget id OpenSCAD.OpenSCAD.Nightly).')
    }
    return $null
}

# ---- Blender ----
function Find-Blender {
    if ($Blender) {
        if (-not (Test-Path -LiteralPath $Blender)) { throw "-Blender path not found: $Blender" }
        return (Resolve-Path -LiteralPath $Blender).Path
    }
    $p = Find-OnPath 'blender'
    if ($p) { return $p }
    $dirs = @('C:\Program Files\Blender Foundation', 'D:\Program Files\Blender Foundation')
    $found = @()
    foreach ($d in $dirs) {
        if (-not (Test-Path -LiteralPath $d)) { continue }
        $found += Get-ChildItem -LiteralPath $d -Recurse -Depth 1 -Filter 'blender.exe' -ErrorAction SilentlyContinue
    }
    if ($found.Count -gt 0) {
        # Newest version folder first; a folder name like "Blender 5.2" sorts by its version.
        $best = $found | Sort-Object @{ Expression = {
                    $m = [regex]::Match($_.FullName, '(\d+(\.\d+)+)')
                    if ($m.Success) { try { [version]$m.Value } catch { [version]'0.0' } } else { [version]'0.0' }
                } }, LastWriteTime -Descending | Select-Object -First 1
        return $best.FullName
    }
    return $null
}

function Get-FirstLine([string]$Text) {
    return (($Text -split "`n" | Where-Object { $_.Trim() } | Select-Object -First 1) + '').Trim()
}

Write-Step "Procedura checkout: $Repo"
if ($DryRun) { Write-Host 'Dry run: nothing will be installed or changed.' }

# ---- detect / install tools ----
$bun = Find-Bun
if (-not $bun) {
    if ($CanInstall -or $DryRun) {
        Install-Winget 'Oven-sh.Bun'
        $bun = Find-Bun
    }
    if (-not $bun -and -not $DryRun) { throw 'Bun not found. Install it (winget id Oven-sh.Bun) or rerun without -NoDeps.' }
    if (-not $bun) { $bun = '<bun, installed by winget>' }
}

$scad = Find-OpenScad
if (-not $scad) {
    if ($CanInstall -or $DryRun) {
        Install-Winget 'OpenSCAD.OpenSCAD.Nightly'
        $scad = Find-OpenScad
    }
    if (-not $scad -and -not $DryRun) {
        throw 'OpenSCAD snapshot with the Manifold backend not found. Install winget id OpenSCAD.OpenSCAD.Nightly or pass -OpenScad <path>.'
    }
    if (-not $scad) { $scad = '<openscad, installed by winget>' }
}

$blender = Find-Blender
if (-not $blender) {
    if ($CanInstall -or $DryRun) {
        Install-Winget 'BlenderFoundation.Blender'
        $blender = Find-Blender
    }
    if (-not $blender -and -not $DryRun) { throw 'Blender not found. Install winget id BlenderFoundation.Blender or pass -Blender <path>.' }
    if (-not $blender) { $blender = '<blender, installed by winget>' }
}

# ---- Python venv ----
if (-not (Test-Path -LiteralPath $VenvPython)) {
    if ($CanInstall -or $DryRun) {
        $uv = Find-OnPath 'uv'
        if (-not $uv) {
            Install-Winget 'astral-sh.uv'
            $uv = Find-OnPath 'uv'
        }
        if (-not $uv) {
            if ($DryRun) { $uv = 'uv' } else { throw 'uv not found after install. Open a new terminal and rerun.' }
        }
        Invoke-Step $uv @('venv', $VenvDir, '--python', '3.13')
    } else {
        throw "Python venv missing at $VenvDir. Rerun without -NoDeps/-Check to create it."
    }
}
if ($CanInstall -or $DryRun) {
    $uv = Find-OnPath 'uv'
    if (-not $uv) {
        if ($DryRun) { $uv = 'uv' } else { throw 'uv not found. Install winget id astral-sh.uv or rerun with a fresh terminal.' }
    }
    Invoke-Step $uv @('pip', 'install', '--python', $VenvPython, 'pillow')
}

# ---- bun install ----
if (-not $Check) {
    Push-Location $Repo
    try { Invoke-Step $bun @('install', '--frozen-lockfile') } finally { Pop-Location }
}

# ---- setup.py ----
$setupArgs = @('-X', 'utf8', (Join-Path $Repo 'mcp\setup.py'), '--agent', $Agent, '--openscad', $scad, '--blender', $blender)
if ($Check) { $setupArgs += '--check' }
Push-Location $Repo
try { Invoke-Step $VenvPython $setupArgs } finally { Pop-Location }

# ---- summary ----
Write-Step 'Summary'
function Show-Tool([string]$Label, [string]$Path, [string[]]$VersionArgs) {
    $ver = ''
    if (-not $DryRun -and $Path -and (Test-Path -LiteralPath $Path)) {
        $r = Invoke-Capture $Path $VersionArgs
        $ver = Get-FirstLine $r.Text
    }
    Write-Host ("  {0,-9} {1}  {2}" -f $Label, $Path, $ver)
}
Show-Tool 'Bun' $bun @('--version')
Show-Tool 'OpenSCAD' $scad @('--version')
Show-Tool 'Blender' $blender @('--version')
Show-Tool 'Python' $VenvPython @('--version')
if ($DryRun) {
    Write-Host 'Dry run finished. Nothing was changed.'
} elseif ($Check) {
    Write-Host 'Check finished. Nothing was written.'
} else {
    Write-Host "Next: restart your agent ($Agent) inside $Repo so it loads the Procedura MCP server."
}
