$ErrorActionPreference = "Stop"

$AppHome = Join-Path $env:LOCALAPPDATA "PDFAnnotationReader"
$AppDir = Join-Path $AppHome "app"
$DownloadZip = Join-Path $env:USERPROFILE "Downloads\pdf-annotation-reader.zip"
$Marker = Join-Path $AppHome "installed-zip-mtime.txt"
New-Item -ItemType Directory -Force -Path $AppHome | Out-Null

function Install-Zip {
    param([string]$ZipPath)

    $TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ([System.Guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
    try {
        Expand-Archive -LiteralPath $ZipPath -DestinationPath $TempDir -Force
        $SourceDir = Join-Path $TempDir "pdf-annotation-reader"
        if (-not (Test-Path $SourceDir)) {
            throw "ZIPの中に pdf-annotation-reader フォルダがありません。"
        }

        New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
        $UserConfig = Join-Path $AppDir "config\user.toml"
        $UserConfigBackup = $null
        if (Test-Path $UserConfig) {
            $UserConfigBackup = Join-Path $TempDir "user.toml.bak"
            Copy-Item $UserConfig $UserConfigBackup -Force
        }

        robocopy $SourceDir $AppDir /E /XD .venv __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) {
            throw "プログラムの更新に失敗しました。robocopy exit code: $LASTEXITCODE"
        }

        if ($UserConfigBackup) {
            New-Item -ItemType Directory -Force -Path (Split-Path $UserConfig) | Out-Null
            Copy-Item $UserConfigBackup $UserConfig -Force
        }

        $Version = Get-Content (Join-Path $AppDir "VERSION.txt") -ErrorAction SilentlyContinue
        Write-Host "PDF注釈リーダーを更新しました: $Version"
    }
    finally {
        Remove-Item $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$UpdateUrlFile = Join-Path $AppDir "config\update_url.txt"
$UpdateUrl = ""
if (Test-Path $UpdateUrlFile) {
    $UpdateUrl = (Get-Content $UpdateUrlFile -TotalCount 1).Trim()
}

if ($UpdateUrl) {
    $TempZip = Join-Path ([System.IO.Path]::GetTempPath()) "pdf-annotation-reader-update.zip"
    try {
        Invoke-WebRequest -Uri $UpdateUrl -OutFile $TempZip
        Install-Zip $TempZip
    }
    catch {
        Write-Host "更新のダウンロードに失敗しました。現在の版で起動します。"
    }
    finally {
        Remove-Item $TempZip -Force -ErrorAction SilentlyContinue
    }
}
elseif (Test-Path $DownloadZip) {
    $ZipMtime = (Get-Item $DownloadZip).LastWriteTimeUtc.Ticks.ToString()
    $InstalledMtime = ""
    if (Test-Path $Marker) {
        $InstalledMtime = (Get-Content $Marker -TotalCount 1).Trim()
    }
    if ($ZipMtime -ne $InstalledMtime) {
        Install-Zip $DownloadZip
        Set-Content -Path $Marker -Value $ZipMtime -Encoding ASCII
    }
}

$RunBat = Join-Path $AppDir "run-windows.bat"
if (-not (Test-Path $RunBat)) {
    Write-Host "アプリ本体がまだ入っていません。"
    Write-Host "pdf-annotation-reader.zip をダウンロードして、もう一度起動してください。"
    Read-Host "Enterキーで閉じます"
    exit 1
}

Set-Location $AppDir
& cmd.exe /c "`"$RunBat`""
