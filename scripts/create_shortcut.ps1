# Creates an "AI Team" shortcut on the Windows desktop that starts ai-team in
# interactive mode, in Windows Terminal when it is installed.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\create_shortcut.ps1
$ErrorActionPreference = "Stop"

$exe = (Get-Command ai-team -ErrorAction SilentlyContinue).Source
if (-not $exe) { throw "ai-team is not installed. Run: pip install -e ." }
$icon = Join-Path $PSScriptRoot "..\assets\ai-team.ico" | Resolve-Path
$desktop = [Environment]::GetFolderPath("Desktop")
$link = Join-Path $desktop "AI Team.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$terminal = (Get-Command wt.exe -ErrorAction SilentlyContinue).Source
if ($terminal) {
    # Windows Terminal renders emoji and non-Latin text correctly
    $shortcut.TargetPath = $terminal
    $shortcut.Arguments = "--title `"AI Team`" -d `"$HOME`" `"$exe`""
} else {
    $shortcut.TargetPath = $exe
}
$shortcut.WorkingDirectory = $HOME
$shortcut.IconLocation = "$icon,0"
$shortcut.Description = "ai-team: your AI subscriptions as one agent team"
$shortcut.Save()
Write-Output "Created: $link"
