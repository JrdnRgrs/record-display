# Run with PowerShell 7 on a machine with Go 1.22+ and Python 3.11+.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Push-Location $PSScriptRoot
$old = @{}
foreach ($key in 'CGO_ENABLED','GOOS','GOARCH','GOARM') {
    $old[$key] = [Environment]::GetEnvironmentVariable($key)
}
try {
    New-Item -ItemType Directory -Force bin | Out-Null
    $env:CGO_ENABLED = '0'
    $native = if ($IsWindows) { 'bin/fingerprint.exe' } else { 'bin/fingerprint' }
    go build -trimpath -o $native .
    python -m unittest
    $env:GOOS = 'linux'
    $env:GOARCH = 'arm'
    $env:GOARM = '6'
    go build -trimpath -ldflags '-s -w' -o bin/fingerprint .
    tar -czf bin/record-display-armv6.tar.gz app.py album.py listener.py services.py stats.py index.html stats.html bin/fingerprint .env.example record-display.service install.sh thirdparty/signature/LICENSE README.md
    tar -czf bin/record-display-client.tar.gz -C client capture.py client.env.example record-display-client.service install.sh uninstall.sh
    tar -czf bin/record-display-server.tar.gz Dockerfile .dockerignore compose.yaml go.mod fingerprint.go thirdparty/signature app.py album.py ingest.py listener.py home.py stream.py services.py stats.py index.html stats.html .env.example README.md
    Get-FileHash bin/record-display-client.tar.gz, bin/record-display-server.tar.gz
} finally {
    foreach ($key in $old.Keys) {
        [Environment]::SetEnvironmentVariable($key, $old[$key])
    }
    Pop-Location
}
