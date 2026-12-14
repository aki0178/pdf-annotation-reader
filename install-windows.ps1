$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$AppHome = Join-Path $env:LOCALAPPDATA "PDFAnnotationReader"
$AppDir = Join-Path $AppHome "app"
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null

$UserConfig = Join-Path $AppDir "config\user.toml"
$UserConfigBackup = $null
if (Test-Path $UserConfig) {
    $UserConfigBackup = Join-Path ([System.IO.Path]::GetTempPath()) "pdf-reader-user.toml.bak"
    Copy-Item $UserConfig $UserConfigBackup -Force
}

robocopy $PSScriptRoot $AppDir /E /XD .venv __pycache__ .git /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "インストールに失敗しました。robocopy exit code: $LASTEXITCODE"
}

if ($UserConfigBackup) {
    New-Item -ItemType Directory -Force -Path (Split-Path $UserConfig) | Out-Null
    Copy-Item $UserConfigBackup $UserConfig -Force
    Remove-Item $UserConfigBackup -Force -ErrorAction SilentlyContinue
}

Copy-Item (Join-Path $PSScriptRoot "launcher-windows.ps1") (Join-Path $AppHome "launcher-windows.ps1") -Force
Copy-Item (Join-Path $PSScriptRoot "launcher-windows.bat") (Join-Path $AppHome "launcher-windows.bat") -Force

$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "PDF注釈リーダー.lnk"
$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = Join-Path $AppHome "launcher-windows.bat"
$Shortcut.WorkingDirectory = $AppHome
$Shortcut.Description = "PDF注釈リーダー"
$Shortcut.Save()

Write-Host "インストールしました。"
Write-Host "デスクトップの「PDF注釈リーダー」から起動してください。"
Write-Host "新しい pdf-annotation-reader.zip をダウンロードしておけば、起動時に自動で取り込みます。"
Read-Host "Enterキーで閉じます"
