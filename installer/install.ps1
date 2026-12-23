# Traductor for Windows, installed straight from its repository.
#
# Downloads the app, puts it in its own folder and runs the setup it brings (Python environment,
# Desktop shortcut, launch). Run again, it brings the latest version and keeps the environment.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-InstallDir <folder>] [-Source <zip or URL>] [-SkipSetup]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Traductor'),
    [string]$Source = 'https://github.com/corbaz/traductor/archive/refs/heads/main.zip',
    [switch]$SkipSetup
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Stop-Install([string]$message) {
    Write-Host "ERROR: $message" -ForegroundColor Red
    exit 1
}

function Test-TraductorTree([string]$dir) {
    $project = Join-Path $dir 'pyproject.toml'
    if (-not (Test-Path -LiteralPath $project)) { return $false }
    return [bool](Select-String -LiteralPath $project -Pattern '^name\s*=\s*"traductor"' -Quiet)
}

Write-Host '============================================================'
Write-Host '  Traductor - installer for Windows'
Write-Host '============================================================'

# A relative folder is taken from where PowerShell stands, not from where the process started.
$InstallDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir)
# Written before anything is removed, so an install stopped half way is still known as ours.
$marker = Join-Path $InstallDir '.traductor-install'

# Only an empty folder or an earlier install (a folder holding the marker) is written over.
if ((Test-Path -LiteralPath $InstallDir) -and (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1)) {
    if (Test-Path -LiteralPath (Join-Path $InstallDir '.git')) {
        Stop-Install "$InstallDir is a git checkout. Run install-windows.bat inside it instead."
    }
    if (-not (Test-Path -LiteralPath $marker)) {
        Stop-Install "$InstallDir is not empty and is not a Traductor install. Nothing was changed."
    }
}

$work = Join-Path ([IO.Path]::GetTempPath()) ('traductor-install-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $zip = Join-Path $work 'traductor.zip'
    if ($Source -match '^https?://') {
        Write-Host '[1/3] Downloading Traductor...'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Source -OutFile $zip
        } catch {
            Stop-Install "The download failed ($($_.Exception.Message)). Nothing was changed."
        }
    } else {
        Write-Host '[1/3] Reading Traductor from a local file...'
        Copy-Item -LiteralPath $Source -Destination $zip
    }

    $tree = Join-Path $work 'tree'
    try {
        # .NET itself, not Expand-Archive: started from PowerShell 7, Windows PowerShell loads that
        # one's archive module, which cannot work here.
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tree)
    } catch {
        Stop-Install "The download could not be opened ($($_.Exception.Message)). Nothing was changed."
    }
    $root = $null
    if (Test-TraductorTree $tree) {
        $root = $tree
    } else {
        $root = Get-ChildItem -LiteralPath $tree -Directory -Force |
            Where-Object { Test-TraductorTree $_.FullName } |
            Select-Object -First 1 -ExpandProperty FullName
    }
    if (-not $root) {
        Stop-Install 'The download is not Traductor. Nothing was changed.'
    }

    Write-Host "[2/3] Installing into $InstallDir ..."
    # A copy of the app running from this folder keeps its environment's files open.
    $environment = (Join-Path $InstallDir '.venv') + '\'
    Get-CimInstance Win32_Process |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($environment, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Set-Content -LiteralPath $marker -Value 'Traductor is installed in this folder by its installer.' -Encoding ASCII
    try {
        # Everything of the earlier version goes, except the environment, which takes long to build.
        Get-ChildItem -LiteralPath $InstallDir -Force |
            Where-Object { $_.Name -ne '.venv' -and $_.Name -ne '.traductor-install' } |
            Remove-Item -Recurse -Force
        Get-ChildItem -LiteralPath $root -Force |
            Copy-Item -Destination $InstallDir -Recurse -Force
    } catch {
        Stop-Install "The files in $InstallDir could not all be replaced ($($_.Exception.Message)). Close Traductor and any window or program using that folder, then run the installer again."
    }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

$version = 'unknown'
$versionFile = Join-Path $InstallDir 'src\traductor\_version.py'
if (Test-Path -LiteralPath $versionFile) {
    $found = Select-String -LiteralPath $versionFile -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($found) { $version = $found.Matches[0].Groups[1].Value }
}
Write-Host "Traductor $version is in $InstallDir"

if ($SkipSetup) { exit 0 }

Write-Host '[3/3] Setting up (the first time this downloads Python and the libraries; it takes a few minutes)...'
# Called by PowerShell itself: through "cmd /c" a folder named with & or ( ) loses its quotes.
& (Join-Path $InstallDir 'install-windows.bat')
exit $LASTEXITCODE
