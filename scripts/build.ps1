# Builds ai-team.exe (PyInstaller, one-folder) and a versioned zip in dist\.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\build.ps1
# Needs: pip install pyinstaller
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Push-Location $root
try {
    $version = (python -c "import ai_team; print(ai_team.__version__)").Trim()
    $parts = ($version -split "[.-]")[0..2] | ForEach-Object { [int]$_ }
    $tuple = "$($parts[0]), $($parts[1]), $($parts[2]), 0"

    # Windows file properties (Details tab) show the version
    $versionFile = Join-Path $root "build\version_info.txt"
    New-Item -ItemType Directory -Force "build" | Out-Null
    @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($tuple), prodvers=($tuple)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'ai-team'),
      StringStruct('FileDescription', 'ai-team: your AI subscriptions as one agent team'),
      StringStruct('FileVersion', '$version'),
      StringStruct('InternalName', 'ai-team'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'ai-team.exe'),
      StringStruct('ProductName', 'ai-team'),
      StringStruct('ProductVersion', '$version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Encoding utf8 $versionFile

    # one-folder (not one-file): starts fast, which matters because every agent
    # starts its own copy of the shared-memo MCP server.
    # Paths are absolute: PyInstaller resolves relative ones against --specpath.
    python -m PyInstaller --noconfirm --clean --onedir --console `
        --name ai-team `
        --icon "$root\assets\ai-team.ico" `
        --version-file $versionFile `
        --add-data "$root\ai_team\default_team.toml;ai_team" `
        --distpath dist --workpath build\pyinstaller --specpath build `
        scripts\pyinstaller_entry.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

    Copy-Item README.md, LICENSE, assets\ai-team.ico, scripts\install.ps1 dist\ai-team\
    $built = (& dist\ai-team\ai-team.exe --version).Trim()
    if ($built -ne "ai-team $version") { throw "Built exe reports '$built', expected 'ai-team $version'" }

    $zip = "dist\ai-team-$version-windows-x64.zip"
    Remove-Item $zip -ErrorAction SilentlyContinue
    Compress-Archive -Path dist\ai-team\* -DestinationPath $zip
    Write-Output "Built $built -> $zip"
} finally {
    Pop-Location
}
