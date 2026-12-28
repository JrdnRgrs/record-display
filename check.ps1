# PowerShell 7. Offline checks before a commit. GitHub Actions runs them again.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force bin | Out-Null
    $helper = if ($IsWindows) { 'bin/fingerprint.exe' } else { 'bin/fingerprint' }
    go build -trimpath -o $helper .
    python -m unittest
    python smoke.py --local
} finally {
    Pop-Location
}
