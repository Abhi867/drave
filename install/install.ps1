<#
.SYNOPSIS
    Drave installer for Windows.

.DESCRIPTION
    Finds Python 3.12 or newer, asking before installing it with winget if it
    is missing. Installs rclone and restic automatically when they are missing,
    since Drave cannot work without them. Then installs the drave package and
    hands off to the tool itself (`drave init-root`,
    `drave schedule install`, `drave doctor`), which owns scheduling, root
    creation and health checks.

    Works from a source checkout (installs that checkout) or as a single
    downloaded file (installs from GitHub, which needs Git).

.PARAMETER TargetDirectory
    The folder to sync. Defaults to the current directory.

.PARAMETER Yes
    Install a missing Python or Git without asking.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install\install.ps1 D:\work
#>
[CmdletBinding()]
param(
    [string]$TargetDirectory = (Get-Location).Path,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'

# Keep in step with requires-python in pyproject.toml and drave.MIN_PYTHON.
$MinPython = [version]'3.12'
$PythonWingetId = 'Python.Python.3.12'
$RepoUrl = 'git+https://github.com/Abhi867/drave'

function Write-Step { param($Message) Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Ok { param($Message) Write-Host $Message -ForegroundColor Green }
function Write-Warn { param($Message) Write-Host "warning: $Message" -ForegroundColor Yellow }
function Stop-WithError {
    param($Message, [int]$Code = 1)
    Write-Host "failed: $Message" -ForegroundColor Red
    exit $Code
}

function Update-SessionPath {
    # winget changes PATH in the registry only. Re-read it so a tool installed a
    # moment ago is found without opening a new window.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function Install-WingetPackage {
    <# Install a package with winget, without asking. Returns whether it installed. #>
    param([string]$Id, [string]$What)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Warn "winget is not available, so $What cannot be installed automatically"
        return $false
    }
    Write-Step "Installing $What"
    & winget install --id $Id -e --accept-source-agreements --accept-package-agreements
    $installed = ($LASTEXITCODE -eq 0)
    Update-SessionPath
    return $installed
}

function Request-WingetInstall {
    <# Ask first, then install. For general-purpose tools such as Python and Git. #>
    param([string]$Id, [string]$What)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Warn "winget is not available, so $What cannot be installed automatically"
        return $false
    }
    if (-not $Yes) {
        $answer = Read-Host "Install $What now with winget? [Y/n]"
        if ($answer -and $answer -notmatch '^(y|yes)$') { return $false }
    }
    return (Install-WingetPackage -Id $Id -What $What)
}

$script:OlderPythons = @()

function Find-Python {
    <#
    The first interpreter that is real and new enough, or $null.

    Two traps decide how this probes. The Microsoft Store alias prints "Python
    was not found..." and exits 0, and py.exe can resolve a shebang onto that
    same stub. So each candidate reports sys.executable and the path is kept only
    if it names a file that exists. `py -3` comes first because it picks the
    newest installed version even when an older one is first on PATH.
    #>
    $candidates = @(
        , @('py', '-3')
        , @('python')
        , @('python3')
        , @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'))
        , @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'))
    )
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        $rest = @($candidate | Select-Object -Skip 1)
        try {
            $output = @(& $exe @rest -c 'import sys, platform; print(sys.executable); print(platform.python_version())' 2>$null)
            if ($output.Count -lt 2) { continue }
            $path = $output[0].Trim()
            # The Store stub's message is not a path; Test-Path can throw on it.
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
            $version = [version]$output[1].Trim()
        } catch {
            continue
        }
        if ($version -ge $MinPython) {
            return @{ Path = $path; Version = $version }
        }
        if ($script:OlderPythons -notcontains "$path ($version)") {
            $script:OlderPythons += "$path ($version)"
        }
    }
    return $null
}

function Repair-ResticAlias {
    <#
    winget installs restic as restic_<version>_windows_amd64.exe, and the
    WinGet\Links alias it promises is unreliable, so `restic` is often not found
    right after installing it. A hard link named restic.exe in the Links folder
    fixes that; hard links need no administrator rights.
    #>
    if (Get-Command restic -ErrorAction SilentlyContinue) { return }
    $packages = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
    if (-not (Test-Path -LiteralPath $packages)) { return }
    $exe = Get-ChildItem -LiteralPath $packages -Recurse -Filter 'restic*.exe' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $exe) { return }
    New-Item -ItemType Directory -Force -Path $links | Out-Null
    try {
        New-Item -ItemType HardLink -Path (Join-Path $links 'restic.exe') -Target $exe.FullName | Out-Null
        Update-SessionPath
        Write-Ok "linked restic.exe -> $($exe.Name)"
    } catch {
        Write-Warn "could not create restic.exe; run restic as $($exe.FullName)"
    }
}

# --- 1. Python ----------------------------------------------------------------
Write-Step "Looking for Python $MinPython or newer"

$python = Find-Python
if (-not $python) {
    if ($script:OlderPythons.Count -gt 0) {
        Write-Warn "found only older Python: $($script:OlderPythons -join ', ')"
    } else {
        Write-Warn 'Python is not installed'
    }
    Write-Host "Drave needs Python $MinPython or newer."
    if (Request-WingetInstall -Id $PythonWingetId -What "Python $MinPython") {
        $python = Find-Python
    }
}
if (-not $python) {
    Write-Host ''
    Write-Host "Install Python $MinPython or newer, then run this installer again:"
    Write-Host "    winget install --id $PythonWingetId -e"
    Write-Host '    or download it from https://www.python.org/downloads/'
    Write-Host ''
    Write-Host "If typing 'python' opens the Microsoft Store, turn off its alias under"
    Write-Host 'Settings > Apps > Advanced app settings > App execution aliases.'
    exit 69
}
Write-Ok "python: $($python.Path) ($($python.Version))"
$pythonExe = $python.Path

# --- 2. rclone and restic ---------------------------------------------------
# Part of Drave rather than separate choices: rclone moves every file and restic
# keeps the history. So they are installed without asking; Python and Git, which
# are general-purpose, are asked about first.
Write-Step 'Setting up rclone and restic (installed automatically when missing)'

if (-not (Get-Command rclone -ErrorAction SilentlyContinue)) {
    [void](Install-WingetPackage -Id 'Rclone.Rclone' -What 'rclone')
}
if (-not (Get-Command rclone -ErrorAction SilentlyContinue)) {
    Stop-WithError 'rclone could not be installed. Install it with: winget install --id Rclone.Rclone -e' 69
}
Write-Ok 'rclone: ready'

if (-not (Get-Command restic -ErrorAction SilentlyContinue)) {
    # Often already installed, only under winget's long file name.
    Repair-ResticAlias
}
if (-not (Get-Command restic -ErrorAction SilentlyContinue)) {
    if (Install-WingetPackage -Id 'restic.restic' -What 'restic') { Repair-ResticAlias }
}
if (Get-Command restic -ErrorAction SilentlyContinue) {
    Write-Ok 'restic: ready'
} else {
    Write-Warn 'restic could not be installed, so revision history is unavailable'
    Write-Host '    Install it later with: winget install --id restic.restic -e'
}

# --- 3. install the package -------------------------------------------------
# From the checkout this script sits in, when there is one; otherwise from GitHub.
$repoRoot = if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $null }
if ($repoRoot -and (Test-Path -LiteralPath (Join-Path $repoRoot 'pyproject.toml'))) {
    $source = $repoRoot
} else {
    $source = $RepoUrl
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Warn 'Git is needed to download Drave from GitHub'
        [void](Request-WingetInstall -Id 'Git.Git' -What 'Git')
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
            Stop-WithError 'Git is required. Install it with: winget install --id Git.Git -e' 69
        }
    }
}

Write-Step "Installing the drave package from $source"
& $pythonExe -m pip install --user --upgrade $source
if ($LASTEXITCODE -ne 0) { Stop-WithError 'pip install failed.' }

# No double quotes inside the Python code: Windows PowerShell 5.1 strips them when
# it passes an argument to a program, so "scripts" would arrive as a bare name.
$scriptsDir = & $pythonExe -c "import sysconfig; print(sysconfig.get_path('scripts', 'nt_user'))"
$draveExe = Join-Path $scriptsDir 'drave.exe'
if (-not (Test-Path -LiteralPath $draveExe)) {
    Stop-WithError "the drave command was not installed at $draveExe"
}
Write-Ok "installed: $draveExe"

# Add the Scripts directory to the user PATH if it is missing. Deliberately the
# *user* PATH, not the machine one: this install is per-user and needs no
# elevation.
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -notlike "*$scriptsDir*") {
    Write-Step "Adding $scriptsDir to your user PATH"
    $updated = if ([string]::IsNullOrEmpty($userPath)) { $scriptsDir } else { "$userPath;$scriptsDir" }
    [Environment]::SetEnvironmentVariable('Path', $updated, 'User')
    Write-Warn 'open a NEW terminal for the PATH change to take effect'
} else {
    Write-Ok "$scriptsDir is already on your user PATH"
}

# --- 4. hand off to the tool ------------------------------------------------
Write-Step "Creating the Drave root at $TargetDirectory"
& $draveExe init-root $TargetDirectory
if ($LASTEXITCODE -ne 0) { Stop-WithError 'could not create the Drave root.' }

$remotes = @(& rclone listremotes 2>$null | Where-Object { $_ })

if ($remotes.Count -eq 0) {
    Write-Warn 'no rclone remote is configured yet'
    Write-Host "    Run 'rclone config' and create a remote, then set 'remote' in:"
    Write-Host "    $TargetDirectory\.drave\settings\settings.json"
    Write-Host '    Finally: drave schedule install; drave doctor'
    exit 0
}

Push-Location $TargetDirectory
try {
    Write-Step 'Registering the daily push'
    & $draveExe schedule install
    if ($LASTEXITCODE -ne 0) { Write-Warn 'could not register the scheduled task' }

    Write-Step 'Checking the installation'
    & $draveExe doctor
    if ($LASTEXITCODE -ne 0) { Write-Warn 'doctor reported problems (see above)' }
} finally {
    Pop-Location
}

Write-Ok "Done. Open a new terminal, then try: drave status"
