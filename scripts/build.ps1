param(
    [switch]$SkipTests,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Development virtual environment not found: $Python"
}

Push-Location $ProjectRoot
try {
    if (-not $SkipTests) {
        & $Python -m pytest
        if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
    }
    & $Python -m PyInstaller --noconfirm --clean "xingqiu-forwarder.spec"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

    if (-not $SkipInstaller) {
        $IsccCommand = Get-Command "iscc.exe" -ErrorAction SilentlyContinue
        if ($IsccCommand) {
            $IsccPath = $IsccCommand.Source
        } else {
            $UserIscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
            if (Test-Path -LiteralPath $UserIscc) {
                $IsccPath = $UserIscc
            } else {
                throw "Inno Setup 6 not found; dist was built but installer was not created"
            }
        }
        & $IsccPath "installer\xingqiu-forwarder.iss"
        if ($LASTEXITCODE -ne 0) { throw "Installer build failed" }
        $Installer = Get-ChildItem "release\*-setup.exe" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        $Hash = Get-FileHash -LiteralPath $Installer.FullName -Algorithm SHA256
        "$($Hash.Hash)  $($Installer.Name)" | Set-Content -Encoding ASCII "$($Installer.FullName).sha256"
        Write-Host "Installer: $($Installer.FullName)"
        Write-Host "SHA-256: $($Hash.Hash)"
    }
}
finally {
    Pop-Location
}
