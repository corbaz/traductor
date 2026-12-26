# Traductor for Windows, installed straight from its repository.
#
# Downloads the app, puts it in its own folder and runs the setup it brings (Python environment,
# Desktop shortcut, launch). Run again, it brings the latest version and keeps the environment.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-InstallDir <folder>] [-Source <zip or URL>] [-SkipSetup]
#
# Traductor itself runs it with -Update when it is opened and there is a newer version (see
# src\traductor\application\self_update.py): nobody is there to answer, a small window says what is
# going on, and Traductor is always opened again, the new one or the one that was there. The app of
# one version runs the installer of a later one: -InstallDir, -Source and -Update keep their meaning.
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Traductor'),
    [string]$Source = 'https://github.com/corbaz/traductor/archive/refs/heads/main.zip',
    [switch]$SkipSetup,
    [switch]$Update
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Whether the Traductor that was open has been closed by this installer.
$script:closed = $false

function Exit-Installer([int]$code) {
    if ($Update) {
        Close-UpdatingWindow
        [Environment]::Exit($code)  # whatever has become of the window's thread
    }
    exit $code
}

function Stop-Install([string]$message, [int]$code = 1) {
    Write-Host "ERROR: $message" -ForegroundColor Red
    $python = Join-Path $InstallDir '.venv\Scripts\pythonw.exe'
    if ($Update -and $script:closed -and (Test-Path -LiteralPath $python)) {
        Start-Process -FilePath $python -ArgumentList '-m', 'traductor', '--update-failed' -WorkingDirectory $InstallDir
    }
    Exit-Installer $code
}

function Get-Version([string]$dir) {
    $file = Join-Path $dir 'src\traductor\_version.py'
    if (Test-Path -LiteralPath $file) {
        $found = Select-String -LiteralPath $file -Pattern 'APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($found) { return $found.Matches[0].Groups[1].Value }
    }
    return 'unknown'
}

# The app in the folder: not its environment, nor what this installer keeps there.
function Get-AppFiles {
    Get-ChildItem -LiteralPath $InstallDir -Force |
        Where-Object { $_.Name -notin '.venv', '.traductor-install', '.previous', '.leaving', '.next', '.discarded' }
}

# Puts the version that was there back in its place and says so; without one, says nothing. Also
# the one an installer that was cut short had set aside: whole, in $previous, or still $leaving.
function Restore-Previous {
    try {
        if (Test-Path -LiteralPath $previous) {
            Get-AppFiles | Remove-Item -Recurse -Force
            Rename-Item -LiteralPath $previous -NewName (Split-Path $leaving -Leaf)
        }
        if (-not (Test-Path -LiteralPath $leaving)) { return '' }
        Get-ChildItem -LiteralPath $leaving -Force | Move-Item -Destination $InstallDir -Force
        Remove-Item -LiteralPath $leaving -Recurse -Force
        return " Traductor $(Get-Version $InstallDir) is back."
    } catch {
        return " Traductor could not be put back as it was ($($_.Exception.Message))."
    }
}

# Throws the version that was there away. Out of its place first: cut short, what is left of it is
# never taken for a whole version to go back to. What cannot be removed waits for the next time.
function Remove-Previous {
    if (Test-Path -LiteralPath $previous) {
        try {
            New-Item -ItemType Directory -Path $discarded -Force | Out-Null
            [IO.Directory]::Move($previous, (Join-Path $discarded ([guid]::NewGuid().ToString('N'))))
        } catch {
            Write-Host "The earlier version could not be removed yet ($($_.Exception.Message))."
        }
    }
    Remove-Item -LiteralPath $discarded -Recurse -Force -ErrorAction SilentlyContinue
}

if ($Update) { . (Join-Path $PSScriptRoot 'updating-window.ps1') }
# What no other line here foresees ends the same way in an update: said, and with a Traductor open.
trap {
    if (-not $Update) { break }
    Stop-Install "The update stopped ($($_.Exception.Message))."
}

function Test-SameLibraries([string]$one, [string]$other) {
    foreach ($name in 'uv.lock', '.python-version') {
        $said = foreach ($dir in $one, $other) {
            $file = Join-Path $dir $name
            if (Test-Path -LiteralPath $file) { [IO.File]::ReadAllText($file) } else { '' }
        }
        if ($said[0] -ne $said[1]) { return $false }
    }
    return $true
}

# The new version was put in place and does not work: the one before it is back, with its libraries.
function Undo-Install([string]$problem, [int]$code = 1) {
    $same = -not (Test-Path -LiteralPath $previous) -or (Test-SameLibraries $previous $InstallDir)
    $back = Restore-Previous
    if (-not $same) {
        $env:PATH = "$env:PATH;$env:USERPROFILE\.local\bin"
        Push-Location -LiteralPath $InstallDir
        try {
            & uv sync --python 3.12
            if ($LASTEXITCODE -ne 0) { throw "uv ended with $LASTEXITCODE" }
        } catch {
            Write-Host "Its libraries could not be put back ($($_.Exception.Message))."
        }
        Pop-Location
    }
    Stop-Install "$problem$back" $code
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
# The version that was there: on its way out, and then whole, until the new one is open. The new one
# is copied beside it first, so that taking its place is only a change of names.
$leaving = Join-Path $InstallDir '.leaving'
$previous = Join-Path $InstallDir '.previous'
$next = Join-Path $InstallDir '.next'
$discarded = Join-Path $InstallDir '.discarded'

# Only an empty folder or an earlier install (a folder holding the marker) is written over.
if ((Test-Path -LiteralPath $InstallDir) -and (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1)) {
    if (Test-Path -LiteralPath (Join-Path $InstallDir '.git')) {
        Stop-Install "$InstallDir is a git checkout. Run install-windows.bat inside it instead."
    }
    if (-not (Test-Path -LiteralPath $marker)) {
        Stop-Install "$InstallDir is not empty and is not a Traductor install. Nothing was changed."
    }
}

if ($Update) {
    # Held until this ends: a Traductor opened meanwhile sees it, and leaves the update alone.
    $underWay = New-Object Threading.Mutex($true, 'Local\TraductorUpdate')
    $env:TRADUCTOR_UPDATE = '1'  # for the setup: it waits for no key
    [Console]::OutputEncoding = [Text.Encoding]::UTF8  # what is said here goes to a file
    Show-UpdatingWindow (Get-Version $InstallDir) (Get-Version (Split-Path $PSScriptRoot))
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
    $script:closed = $true
    $running = @(Get-CimInstance Win32_Process |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($environment, [StringComparison]::OrdinalIgnoreCase) } |
        Select-Object -ExpandProperty ProcessId)
    if ($running) {
        Stop-Process -Id $running -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $running -Timeout 10 -ErrorAction SilentlyContinue
    }

    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Set-Content -LiteralPath $marker -Value 'Traductor is installed in this folder by its installer.' -Encoding ASCII
    [void](Restore-Previous)
    Remove-Item -LiteralPath $discarded -Recurse -Force -ErrorAction SilentlyContinue
    try {
        if (Test-Path -LiteralPath $next) { Remove-Item -LiteralPath $next -Recurse -Force }
        New-Item -ItemType Directory -Path $next | Out-Null
        Get-ChildItem -LiteralPath $root -Force | Copy-Item -Destination $next -Recurse -Force
    } catch {
        $problem = $_.Exception.Message
        Remove-Item -LiteralPath $next -Recurse -Force -ErrorAction SilentlyContinue
        Stop-Install "The files could not all be copied into $InstallDir ($problem). Free some space, then run the installer again."
    }
    try {
        # Everything of the earlier version goes aside, except the environment, which takes long to build.
        if (Get-AppFiles) {
            New-Item -ItemType Directory -Path $leaving | Out-Null
            Get-AppFiles | Move-Item -Destination $leaving
            Rename-Item -LiteralPath $leaving -NewName (Split-Path $previous -Leaf)
        }
        Get-ChildItem -LiteralPath $next -Force | Move-Item -Destination $InstallDir
        Remove-Item -LiteralPath $next -Recurse -Force
    } catch {
        $problem = $_.Exception.Message
        $back = Restore-Previous
        Remove-Item -LiteralPath $next -Recurse -Force -ErrorAction SilentlyContinue
        Stop-Install "The files in $InstallDir could not all be replaced ($problem).$back Close Traductor and any window or program using that folder, then run the installer again."
    }
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

$version = Get-Version $InstallDir
Write-Host "Traductor $version is in $InstallDir"

if ($SkipSetup) {
    Remove-Previous
    exit 0
}

Write-Host '[3/3] Setting up (the first time this downloads Python and the libraries; it takes a few minutes)...'
# Called by PowerShell itself: through "cmd /c" a folder named with & or ( ) loses its quotes.
& (Join-Path $InstallDir 'install-windows.bat')
$code = $LASTEXITCODE
if ($code -ne 0) { Undo-Install "Traductor $version could not be set up." $code }
if ($Update -and -not (Wait-ForTraductor $version $environment)) {
    Undo-Install "Traductor $version did not stay open on this computer."
}
Remove-Previous
Exit-Installer 0
