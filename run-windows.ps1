$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Test-PythonCandidate {
    param([string[]]$Command)
    try {
        $version = & $Command[0] @($Command[1..($Command.Count - 1)] + @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")) 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $parts = "$version".Trim().Split(".")
        $major = [int]$parts[0]
        $minor = [int]$parts[1]
        if ($major -eq 3 -and $minor -ge 11 -and $minor -le 13) {
            return @{ Command = $Command; Version = "$major.$minor" }
        }
    } catch {
        return $null
    }
    return $null
}

$candidates = @(
    @("py", "-3.12"),
    @("py", "-3.11"),
    @("py", "-3.13"),
    @("py", "-3"),
    @("python"),
    @("python3")
)
$python = $null
foreach ($candidate in $candidates) {
    $python = Test-PythonCandidate $candidate
    if ($python) { break }
}
if (-not $python) {
    Write-Host "Python 3.11〜3.13 が見つかりません。"
    Write-Host "python.org から Python 3.12 をインストールし、PATHへ追加してください。"
    Read-Host "Enterキーで閉じます"
    exit 1
}
Write-Host "Python $($python.Version) を使います: $($python.Command -join ' ')"

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $python.Command[0] @($python.Command[1..($python.Command.Count - 1)] + @("-m", "venv", ".venv"))
    if ($LASTEXITCODE -ne 0) { throw "仮想環境の作成に失敗しました。" }
}

$previousErrorAction = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $venvPython -c "import PySide6, fitz, pikepdf, fontTools" 2>$null
$importExitCode = $LASTEXITCODE
$ErrorActionPreference = $previousErrorAction
if ($importExitCode -ne 0) {
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "依存関係のインストールに失敗しました。" }
}

if (-not (Test-Path "samples\sample-drawing.pdf")) {
    & $venvPython scripts\make_sample.py
}
$env:PYTHONPATH = "src"
& $venvPython -m pdf_annotation_reader samples\sample-drawing.pdf
Read-Host "Enterキーで閉じます"
