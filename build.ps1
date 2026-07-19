# Builds all four Julinote apps with PyInstaller, then compiles the
# Inno Setup wizard (installer.iss) into installer_output\JulinoteSetup.exe.
#
#   powershell -File installer\build.ps1
#
# Requires: Python + pip install -r requirements.txt (done automatically
# below), and Inno Setup 6 (ISCC.exe) installed.

$ErrorActionPreference = "Stop"

$installerDir = $PSScriptRoot
$root = Split-Path -Parent $installerDir
Set-Location $root

Write-Host "==> Installing Python dependencies..." -ForegroundColor Cyan
pip install -r requirements.txt

Write-Host "==> Cleaning previous build/dist output..." -ForegroundColor Cyan
Remove-Item -Recurse -Force "$root\build" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "$root\dist" -ErrorAction SilentlyContinue

$apps = @(
    # server is --windowed (no console) so it runs invisibly in the
    # background with no taskbar presence, same as receiver.py's
    # philosophy - see server.py's module docstring for why it has no
    # tray icon like receiver.py does (pystray tripped a Defender
    # false-positive there; not worth risking for server.exe too).
    @{ Name = "server";   Script = "server.py";   Windowed = $true },
    @{ Name = "teacher";  Script = "teacher.py";  Windowed = $true },
    @{ Name = "receiver"; Script = "receiver.py"; Windowed = $true },
    @{ Name = "student";  Script = "student.py";  Windowed = $true }
)

foreach ($app in $apps) {
    Write-Host "==> Building $($app.Name).exe ..." -ForegroundColor Cyan
    $pyArgs = @("-m", "PyInstaller", "--name", $app.Name, "--noconfirm", "--clean")
    if ($app.Windowed) { $pyArgs += "--windowed" } else { $pyArgs += "--console" }
    # --icon sets the .exe's own icon (Explorer, taskbar, Start menu,
    # Alt-Tab). --add-data bundles the same file so the running app can
    # also load it at runtime (window title-bar icon via iconbitmap(),
    # receiver.py's tray icon) - see config.py's resource_dir().
    $pyArgs += @("--icon", "$root\assets\icons\julinote.ico",
                 "--add-data", "$root\assets;assets")
    $pyArgs += $app.Script
    python @pyArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $($app.Name)" }
}

$innoCandidates = @(
    "$env:LocalAppData\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$iscc = $innoCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "Inno Setup (ISCC.exe) not found. Install it first: winget install JRSoftware.InnoSetup"
}

Write-Host "==> Compiling installer with Inno Setup..." -ForegroundColor Cyan
& $iscc "$installerDir\installer.iss"
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed" }

Write-Host "==> Publishing auto-update package..." -ForegroundColor Cyan
$version = (python -c "import config; print(config.APP_VERSION)").Trim()
$updatesOut = "$root\installer_output\updates"
Remove-Item -Recurse -Force $updatesOut -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $updatesOut | Out-Null

# Server is excluded - it hosts these files and stays on the manual
# installer-reinstall path (see plan notes / server.py's UPDATES_DIR).
$updateApps = @("teacher", "receiver", "student")
$manifest = @{ version = $version }
$nameMap = @{ teacher = "teacher"; receiver = "ict"; student = "student" }

foreach ($appName in $updateApps) {
    $zipName = "${appName}_${version}.zip"
    $zipPath = "$updatesOut\$zipName"
    Compress-Archive -Path "$root\dist\$appName\*" -DestinationPath $zipPath -Force
    $hash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLower()
    $manifest[$nameMap[$appName]] = @{ file = $zipName; sha256 = $hash }
    Write-Host "    $zipName  ($hash)"
}

$manifestJson = $manifest | ConvertTo-Json
# Windows PowerShell 5.1's Set-Content has no true no-BOM UTF-8 option
# (that's PS Core only), and a BOM breaks json.load() on the server side
# (bit us earlier with server_settings.json) - write via .NET instead.
[System.IO.File]::WriteAllText("$updatesOut\latest.json", $manifestJson,
    (New-Object System.Text.UTF8Encoding $false))

Write-Host "==> Done." -ForegroundColor Green
Write-Host "    Installer:      installer_output\JulinoteSetup.exe" -ForegroundColor Green
Write-Host "    Update package: installer_output\updates\  (copy this folder's" -ForegroundColor Green
Write-Host "                    contents into the Server install's updates\ folder" -ForegroundColor Green
Write-Host "                    to publish this version to already-installed clients)" -ForegroundColor Green
