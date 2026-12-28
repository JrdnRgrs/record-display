# PowerShell 7. Point the Portainer stack at a published image version.
#   ./deploy.ps1             the newest v* tag in this checkout
#   ./deploy.ps1 v1.0        that version, also the way to roll back
#   ./deploy.ps1 -CheckOnly  pull and probe the image, leave the stack alone
# GitHub Actions builds the images. DEPLOY_HOST, DEPLOY_URL, PORTAINER_URL and
# PORTAINER_API_KEY come from .env.
[CmdletBinding()]
param([string]$Version, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$repository = 'ghcr.io/jrdnrgrs/record-display'
Push-Location $PSScriptRoot
try {
    $settings = @{}
    foreach ($line in Get-Content .env) {
        if ($line -match '^\s*([A-Z_]+)\s*=\s*["'']?([^"''\s]+)') { $settings[$Matches[1]] = $Matches[2] }
    }
    foreach ($name in 'DEPLOY_HOST', 'DEPLOY_URL', 'PORTAINER_URL', 'PORTAINER_API_KEY') {
        if (-not $settings[$name]) { throw "Set $name in .env" }
    }
    if (-not $Version) { $Version = git tag --list 'v*' --sort=-version:refname | Select-Object -First 1 }
    if ($Version -notmatch '^(v\d[\w.-]*|edge)$') { throw "Not a published version: '$Version'" }
    $image = "${repository}:$Version"
    $server = $settings.DEPLOY_HOST
    $ssh = @('-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', $server)

    # Read the stack first, so a wrong key or an unexpected file stops everything early.
    # Portainer's certificate is self-signed. Variables are sent back unchanged and never printed.
    $api = @{ Headers = @{ 'X-API-Key' = $settings.PORTAINER_API_KEY }; SkipCertificateCheck = $true }
    $base = "$($settings.PORTAINER_URL)/api/stacks"
    $stack = @(Invoke-RestMethod $base @api -TimeoutSec 15 | ForEach-Object { $_ } | Where-Object Name -eq 'record-display')
    if ($stack.Count -ne 1) { throw "Found $($stack.Count) stacks named record-display" }
    $stack = $stack[0]
    $file = (Invoke-RestMethod "$base/$($stack.Id)/file" @api -TimeoutSec 15).StackFileContent
    if (-not $file -or -not $stack.Env) { throw 'The stack file or variables came back empty' }
    $pattern = '(?m)^([ \t]*image:[ \t]*)["'']?((?:' + [regex]::Escape($repository) + '|record-display):[\w.-]+)["'']?'
    $lines = [regex]::Matches($file, $pattern)
    if ($lines.Count -ne 1) { throw "Expected one record-display image line in the stack, found $($lines.Count)" }
    $previous = $lines[0].Groups[2].Value
    Write-Host "$previous -> $image"

    # Pull while the old container keeps running, then probe the image with no
    # network, credentials or real data.
    ssh @ssh "docker pull -q $image"
    $probe = 'docker run --rm -i --network=none --read-only --tmpfs /data:uid=10001,gid=10001 -e CAPTURE_TOKEN=offlineonly0000000000000000000000000000'
    Get-Content smoke.py -Raw | ssh @ssh "$probe $image python3 - --inside"
    if ($CheckOnly) { Write-Host 'Image is good. The stack was not changed.'; return }

    try { $state = (Invoke-RestMethod "$($settings.DEPLOY_URL)/api/now" -TimeoutSec 8).state } catch { $state = 'Down' }
    if ($state -notin 'Standby', 'Capture offline', 'Down') {
        Write-Host "A record is playing ($state). The current song starts over."
    }
    # Same request as Update the stack in the editor. Only the image line changes.
    New-Item -ItemType Directory -Force bin | Out-Null
    Set-Content bin/stack-previous.yml $file -NoNewline
    $body = @{
        stackFileContent = [regex]::Replace($file, $pattern, { param($m) $m.Groups[1].Value + $image })
        env = @($stack.Env); prune = $false; pullImage = $false
    }
    if ($stack.Webhook) { $body.webhook = $stack.Webhook }
    try {
        Invoke-RestMethod -Method Put "$base/$($stack.Id)?endpointId=$($stack.EndpointId)" @api -TimeoutSec 90 `
            -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Depth 6) | Out-Null
    } catch {
        $code = [int]$_.Exception.Response.StatusCode
        $why = if ($code) { "HTTP $code" } else { $_.Exception.Message }
        throw "The Portainer update failed ($why). Check the stack in Portainer, it used $previous before."
    }
    Write-Host 'Stack updated. Waiting for the new container to be healthy...'
    $check = 'want=$(docker image inspect -f "{{.Id}}" IMAGE)
for i in $(seq 45); do
    have=$(docker inspect -f "{{.Image}} {{.State.Health.Status}}" record-display 2>/dev/null || true)
    if [ "$have" = "$want healthy" ]; then
        docker inspect -f "Running {{.Config.Image}}, healthy, started {{.State.StartedAt}}" record-display
        exit 0
    fi
    sleep 2
done
echo "Expected $want healthy, found $have" >&2
exit 1'
    try { ssh @ssh ($check.Replace('IMAGE', $image).Replace("`r", '')) }
    catch { throw "The new container is not healthy. Set the image line back to $previous in Portainer." }
    Write-Host 'Deployed.'
} finally {
    Pop-Location
}
