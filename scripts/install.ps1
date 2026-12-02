# Installs (or updates) ai-team for the current user:
#   %LOCALAPPDATA%\Programs\ai-team, a desktop shortcut, the user PATH and the
#   shared-memo server registration in Antigravity.
# Run it from an unzipped release folder, or from the repo after scripts\build.ps1:
#   powershell -ExecutionPolicy Bypass -File install.ps1
param([string]$Source)
$ErrorActionPreference = "Stop"

if (-not $Source) {
    # inside a release folder the exe sits next to this script; in the repo it is in dist\
    if (Test-Path (Join-Path $PSScriptRoot "ai-team.exe")) {
        $Source = $PSScriptRoot
    } else {
        $Source = Join-Path $PSScriptRoot "..\dist\ai-team"
    }
}
$Source = [IO.Path]::GetFullPath($Source).TrimEnd("\")
if (-not (Test-Path (Join-Path $Source "ai-team.exe"))) { throw "ai-team.exe not found in $Source" }

$dest = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA "Programs\ai-team")).TrimEnd("\")
$running = Get-Process ai-team -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$dest\*" }
if ($running) { throw "ai-team is running from $dest. Close it (and any running team job) first." }

if ($Source -ne $dest) {  # running install.ps1 from the installed folder itself needs no copy
    if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
    New-Item -ItemType Directory -Force $dest | Out-Null
    Copy-Item (Join-Path $Source "*") $dest -Recurse -Force
}
$exe = Join-Path $dest "ai-team.exe"
$version = (& $exe --version).Trim()

# desktop shortcut (Windows Terminal when available)
$desktop = [Environment]::GetFolderPath("Desktop")
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut((Join-Path $desktop "AI Team.lnk"))
$terminal = (Get-Command wt.exe -ErrorAction SilentlyContinue).Source
if ($terminal) {
    $link.TargetPath = $terminal
    $link.Arguments = "--title `"AI Team`" -d `"$HOME`" `"$exe`""
} else {
    $link.TargetPath = $exe
}
$link.WorkingDirectory = $HOME
$link.IconLocation = "$(Join-Path $dest 'ai-team.ico'),0"
$link.Description = $version
$link.Save()

# user PATH, so `ai-team` works in any terminal
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($userPath -split ";") -notcontains $dest) {
    [Environment]::SetEnvironmentVariable("Path", (($userPath.TrimEnd(";"), $dest) -join ";"), "User")
    Write-Output "Added $dest to your user PATH (open a new terminal to use it)."
}

# point Antigravity's shared-memo server at this install
if (Get-Command agy -ErrorAction SilentlyContinue) { & $exe mcp install | Out-Null }

Write-Output "Installed $version to $dest"
