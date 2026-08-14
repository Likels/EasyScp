$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

python -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller is missing. Installing it..."
    python -m pip install pyinstaller
}

python scripts\prepare_scrcpy.py --force
if ($LASTEXITCODE -ne 0) {
    throw "Failed to prepare the scrcpy runtime."
}

Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name AndroidMirror `
    --add-data "tools;tools" `
    app.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$Version = "dev"
if (Test-Path ".git") {
    $PreviousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $Version = git describe --tags --always --dirty 2>$null
    if ($LASTEXITCODE -ne 0) {
        $Version = "dev"
    }
    $ErrorActionPreference = $PreviousErrorAction
}

$ReleaseDir = Join-Path $ProjectRoot "release"
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null

$ZipPath = Join-Path $ReleaseDir "AndroidMirror-windows-x86_64-$Version.zip"
Compress-Archive -Force -Path "dist\AndroidMirror.exe", "README.md" -DestinationPath $ZipPath

Write-Host ""
Write-Host "Portable package: $ZipPath"

$IsccPath = $null
$IsccCommand = Get-Command iscc.exe -ErrorAction SilentlyContinue
if ($IsccCommand) {
    $IsccPath = $IsccCommand.Source
}
if (-not $IsccPath) {
    $UserIscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
    if (Test-Path $UserIscc) {
        $IsccPath = $UserIscc
    }
}
if ($IsccPath) {
    Write-Host "Inno Setup found. Building Windows installer..."
    & $IsccPath "/DMyAppVersion=$Version" "packaging\installer_windows.iss"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup build failed."
    }
} else {
    Write-Host "Inno Setup is not installed; skipping the .exe installer."
}
