# PowerShell 7. Test, build on the Docker host, then redeploy the Portainer stack.
# DEPLOY_HOST, DEPLOY_URL, PORTAINER_URL and PORTAINER_API_KEY come from .env.
# Without PORTAINER_API_KEY it stops after the build.
[CmdletBinding()]
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Push-Location $PSScriptRoot
function Get-Setting([string]$Name) {
    if (Test-Path .env) {
        (Get-Content .env | Select-String ('^\s*' + $Name + '\s*=\s*["'']?([^"''\s]+)')).Matches |
            ForEach-Object { $_.Groups[1].Value } | Select-Object -Last 1
    }
}
try {
    $server = Get-Setting DEPLOY_HOST
    if (-not $CheckOnly -and -not $server) { throw 'Set DEPLOY_HOST in .env to the SSH alias of the Docker host.' }
    New-Item -ItemType Directory -Force bin | Out-Null
    $helper = if ($IsWindows) { 'bin/fingerprint.exe' } else { 'bin/fingerprint' }
    go build -trimpath -o $helper .
    python -m unittest
    python smoke.py --local
    $files = @('Dockerfile', '.dockerignore', 'go.mod', 'fingerprint.go',
               'thirdparty/signature', 'app.py', 'listener.py', 'album.py',
               'services.py', 'ingest.py', 'home.py', 'stream.py', 'index.html')
    # Use byte streams even in versions of PowerShell that transcode native pipelines.
    $archive = 'bin/server-build.tar.gz'
    tar -czf $archive @files
    python -c "import tarfile,sys; print('Build context:', ', '.join(tarfile.open(sys.argv[1]).getnames()))" $archive
    if ($CheckOnly) { return }

    ssh -T -o BatchMode=yes -o ConnectTimeout=8 $server 'docker info --format "{{.Architecture}}"'
    $tag = 'record-display:build-' + [guid]::NewGuid().ToString('N').Substring(0,12)
    function Send-RecordDisplayInput([string]$File, [string]$Command) {
        $start = [System.Diagnostics.ProcessStartInfo]::new('ssh')
        foreach ($argument in @('-T','-o','BatchMode=yes','-o','ConnectTimeout=8',$server,$Command)) {
            $start.ArgumentList.Add($argument)
        }
        $start.UseShellExecute = $false
        $start.RedirectStandardInput = $true
        $start.StandardInputEncoding = [Text.UTF8Encoding]::new($false)
        $proc = [System.Diagnostics.Process]::Start($start)
        try {
            $source = [IO.File]::OpenRead((Resolve-Path -LiteralPath $File).Path)
            try { $source.CopyTo($proc.StandardInput.BaseStream) }
            finally { $source.Dispose(); $proc.StandardInput.Close() }
            $proc.WaitForExit()
            if ($proc.ExitCode -ne 0) { throw "Remote operation failed (exit $($proc.ExitCode))" }
        } finally { $proc.Dispose() }
    }
    $revision = git describe --always --dirty --abbrev=12
    Send-RecordDisplayInput $archive "docker build --label org.opencontainers.image.revision=$revision -t $tag -"
    $probe = 'docker run --rm -i --network=none --read-only --tmpfs /data:uid=10001,gid=10001 -e CAPTURE_TOKEN=offlineonly0000000000000000000000000000'
    Send-RecordDisplayInput 'smoke.py' "$probe $tag python3 - --inside"
    $promote = 'set -e
if docker container inspect record-display >/dev/null 2>&1; then
    docker image tag "$(docker container inspect -f "{{.Image}}" record-display)" record-display:previous
elif docker image inspect record-display:local >/dev/null 2>&1; then
    docker image tag record-display:local record-display:previous
fi
docker image tag CANDIDATE record-display:local
docker image rm CANDIDATE'
    ssh -T -o BatchMode=yes $server ($promote.Replace('CANDIDATE',$tag).Replace("`r",''))
    $manual = 'In Portainer update the record-display stack with re-pull unchecked.'
    $key = Get-Setting PORTAINER_API_KEY
    $portainer = Get-Setting PORTAINER_URL
    if (-not $key -or -not $portainer) { Write-Host "Image verified. $manual"; return }

    # Deploying during a record is fine. It only loses the current listen.
    try { $state = (Invoke-RestMethod "$(Get-Setting DEPLOY_URL)/api/now" -TimeoutSec 8).state } catch { $state = 'Down' }
    if ($state -notin 'Standby', 'Capture offline', 'Down') {
        Write-Host "A record is playing ($state). The current song starts over."
    }
    # Same request as Update the stack with re-pull off. The stack's own file and
    # variables are read back and sent unchanged, and never printed. Stack webhooks
    # were tried first, but Portainer 2.45 returns 204 without redeploying.
    # Use a LAN address for PORTAINER_URL. Portainer's certificate is self-signed.
    $api = @{ Headers = @{ 'X-API-Key' = $key }; SkipCertificateCheck = $true }
    $base = "$portainer/api/stacks"
    Write-Host 'Image ready. Updating the Portainer stack...'
    try {
        $stack = @(Invoke-RestMethod $base @api -TimeoutSec 15 | ForEach-Object { $_ } | Where-Object Name -eq 'record-display')
        if ($stack.Count -ne 1) { throw "found $($stack.Count) stacks named record-display" }
        $stack = $stack[0]
        $file = (Invoke-RestMethod "$base/$($stack.Id)/file" @api -TimeoutSec 15).StackFileContent
        if (-not $file -or -not $stack.Env) { throw 'the stack file or variables came back empty' }
        $body = @{ stackFileContent = $file; env = @($stack.Env); prune = $false; pullImage = $false }
        if ($stack.Webhook) { $body.webhook = $stack.Webhook }
        Invoke-RestMethod -Method Put "$base/$($stack.Id)?endpointId=$($stack.EndpointId)" @api -TimeoutSec 90 `
            -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Depth 6) | Out-Null
    } catch {
        $code = [int]$_.Exception.Response.StatusCode
        $why = if ($code) { "HTTP $code" } else { $_.Exception.Message }
        throw "Image is ready but the Portainer update failed ($why). $manual"
    }
    Write-Host 'Stack updated. Waiting for the new container to be healthy...'
    $check = 'want=$(docker image inspect -f "{{.Id}}" record-display:local)
for i in $(seq 30); do
    have=$(docker inspect -f "{{.Image}} {{.State.Health.Status}}" record-display 2>/dev/null || true)
    if [ "$have" = "$want healthy" ]; then
        docker inspect -f "Running {{index .Config.Labels \"org.opencontainers.image.revision\"}}, healthy, started {{.State.StartedAt}}" record-display
        exit 0
    fi
    sleep 2
done
echo "Not redeployed. Expected $want healthy, found $have" >&2
exit 1'
    ssh -T -o BatchMode=yes $server ($check.Replace("`r",''))
    Write-Host 'Deployed.'
} finally {
    Pop-Location
}
