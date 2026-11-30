<#
.SYNOPSIS
  Build the Windows x64 MSI: dist\slowquery-<version>-x64.msi

.DESCRIPTION
  Bundles the official embeddable Python, SlowQuery with its dependencies
  (all DBMS drivers, waitress), the static files and the launchers, and packs
  them with WiX Toolset 3. Python and WiX are downloaded into build\msi-cache
  (nothing is installed). Needs a local Python of the same minor version as
  -PythonVersion to run pip.

  pwsh tools\build_msi.ps1 [-PythonVersion 3.13.3]
#>
param(
    [string]$PythonVersion = "3.13.3",
    [string]$WixUrl = "https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip"
)
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$root = Split-Path -Parent $PSScriptRoot
$version = (Select-String -Path "$root\pyproject.toml" -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$minor = ($PythonVersion -split '\.')[0..1] -join '.'
$pyTag = ($PythonVersion -split '\.')[0..1] -join ''
$cache = "$root\build\msi-cache"
$work = "$root\build\msi"
$stage = "$work\stage"

function Get-Cached([string]$url) {
    $file = Join-Path $cache (Split-Path -Leaf $url)
    if (-not (Test-Path $file)) {
        Write-Host "download $url"
        Invoke-WebRequest -Uri $url -OutFile "$file.part"
        Move-Item "$file.part" $file
    }
    return $file
}

function Invoke-Checked([string]$exe, [string[]]$arguments) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { throw "$exe failed ($LASTEXITCODE)" }
}

New-Item -ItemType Directory -Force $cache, "$root\dist" | Out-Null
if (Test-Path $work) { Remove-Item -Recurse -Force $work }
New-Item -ItemType Directory -Force "$stage\python", "$stage\lib", "$stage\bin", "$stage\conf", "$stage\static", "$work\wheel" | Out-Null

# 1. Embeddable Python; let it find the libraries in ..\lib
$pyZip = Get-Cached "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
Expand-Archive $pyZip "$stage\python"
Set-Content -Encoding ascii "$stage\python\python$pyTag._pth" @("python$pyTag.zip", ".", "..\lib", "import site")

# 2. SlowQuery and its dependencies, as wheels for that Python
$python = (& py "-$minor" -c "import sys; print(sys.executable)")
if ($LASTEXITCODE -ne 0) { throw "Python $minor is needed to run pip (py -$minor)" }
Invoke-Checked $python @("-m", "pip", "wheel", "--no-deps", "--quiet", "-w", "$work\wheel", $root)
$wheel = (Get-ChildItem "$work\wheel\slowquery-*.whl").FullName
Invoke-Checked $python @("-m", "pip", "install", "--quiet", "--disable-pip-version-check",
    "--target", "$stage\lib", "--platform", "win_amd64", "--python-version", $minor,
    "--implementation", "cp", "--only-binary=:all:",
    "$wheel[mongodb,postgresql,mssql]", "waitress", "tzdata")
Remove-Item -Recurse -Force "$stage\lib\bin" -ErrorAction SilentlyContinue  # pip's script stubs

# 3. Static files, sample configuration, launchers (CRLF for cmd.exe)
foreach ($dir in "js", "css", "img") { Copy-Item -Recurse "$root\$dir" "$stage\static\$dir" }
Copy-Item "$root\conf\config.sample.py" "$stage\conf\"
Copy-Item "$root\LICENSE" "$stage\LICENSE.txt"
Copy-Item "$root\README.md" "$stage\README.md"
foreach ($cmd in Get-ChildItem "$root\packaging\msi\*.cmd") {
    $text = (Get-Content -Raw $cmd.FullName) -replace "`r?`n", "`r`n"
    [System.IO.File]::WriteAllText("$stage\bin\$($cmd.Name)", $text, [System.Text.Encoding]::ASCII)
}

# 4. MSI
$wix = "$cache\wix314"
if (-not (Test-Path "$wix\candle.exe")) { Expand-Archive (Get-Cached $WixUrl) $wix }
Invoke-Checked "$wix\heat.exe" @("dir", $stage, "-nologo", "-cg", "StageFiles", "-dr", "INSTALLDIR",
    "-srd", "-sreg", "-scom", "-ag", "-var", "var.StageDir", "-out", "$work\files.wxs")
Invoke-Checked "$wix\candle.exe" @("-nologo", "-arch", "x64", "-dVersion=$version", "-dStageDir=$stage",
    "-out", "$work\", "$root\packaging\msi\slowquery.wxs", "$work\files.wxs")
$msi = "$root\dist\slowquery-$version-x64.msi"
Invoke-Checked "$wix\light.exe" @("-nologo", "-sval", "-out", $msi, "$work\slowquery.wixobj", "$work\files.wixobj")
Get-Item $msi | Select-Object Name, Length
