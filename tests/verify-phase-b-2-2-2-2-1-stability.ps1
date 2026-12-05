# 独立运行三组 Celery 消费与 Compose 健康检查，保留各子运行原始证据。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8)
$folder = Join-Path $root "docs/reviews/PHASE_B_2_2_2_2_1_EVIDENCE/$runId"
New-Item -ItemType Directory $folder -Force | Out-Null
$failed = $false
foreach ($round in 1..3) {
    foreach ($target in 'celery', 'compose') {
        $timer = [Diagnostics.Stopwatch]::StartNew()
        $log = Join-Path $folder "$round-$target.log"
        if ($target -eq 'celery') {
            pwsh -NoProfile -File (Join-Path $PSScriptRoot 'verify-phase-b-2-2-2-1.ps1') -CeleryStabilityOnly 2>&1 |
                Tee-Object $log
        } else {
            pwsh -NoProfile -File (Join-Path $PSScriptRoot 'verify-runtime-security-deployment.ps1') 2>&1 |
                Tee-Object $log
        }
        $code = $LASTEXITCODE
        "$round $target exit=$code elapsed_ms=$($timer.ElapsedMilliseconds)" |
            Tee-Object (Join-Path $folder 'results.log') -Append
        if ($code -ne 0) { $failed = $true }
    }
}
if ($failed) { exit 1 }
