# 一次性真实 PostgreSQL/Redis 验收。只允许正向迁移。
param([switch]$FromPopulated18, [switch]$CeleryStabilityOnly, [switch]$InvalidPermitHistoryOnly, [switch]$ReservationOnly, [switch]$ConsumptionPrerequisitesOnly, [switch]$TrustedRequestsOnly, [switch]$ExecutionAuthorityOnly, [switch]$ProofKeysOnly, [switch]$RecoveryEvidenceStorageOnly, [switch]$EvidenceRegistrationOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,12)
$evidence = Join-Path $root "docs/reviews/PHASE_B_2_2_2_1_EVIDENCE/runs/$runId"
New-Item -ItemType Directory $evidence | Out-Null
$name = "travel-pg-baseline-$runId"
$redis = 'travel-relay-schema-' + [guid]::NewGuid().ToString('N').Substring(0,8) + '-redis'
$pw = [guid]::NewGuid().ToString('N')
$db = 'relay_test_baseline'
$clear = @('DATABASE_URL','REDIS_URL','CELERY_BROKER_URL','CELERY_RESULT_BACKEND',
    'TASK_KERNEL_TEST_LEDGER_REPOSITORY_URL','TASK_KERNEL_TEST_LEDGER_ADMIN_URL',
    'TASK_KERNEL_TEST_LEDGER_GATEWAY_URL','TASK_KERNEL_TEST_INTENT_URL')
$names = $clear + @('PYTHONPATH','PG_BASELINE_PORT','PG_BASELINE_PASSWORD','DATABASE_MIGRATION_URL',
    'TASK_KERNEL_TEST_MIGRATION_URL','TASK_KERNEL_TEST_DATABASE_URL','TASK_KERNEL_TEST_ADMIN_URL',
    'TASK_KERNEL_TEST_DISPATCH_URL','TASK_KERNEL_TEST_OPERATOR_URL','TASK_KERNEL_TEST_RELAY_URL',
    'TASK_KERNEL_TEST_RECEIPT_A_URL','TASK_KERNEL_TEST_RECEIPT_B_URL','TASK_KERNEL_TEST_IDEM_A_URL',
    'TASK_KERNEL_TEST_IDEM_B_URL','RELAY_TEST_BROKER_URL','RELAY_TEST_BAD_BROKER_URL',
    'RELAY_TEST_REDIS_CONTAINER')
$saved = @{}
foreach ($var in $names) { $saved[$var] = [Environment]::GetEnvironmentVariable($var,'Process') }
$commandLog = Join-Path $evidence 'commands.log'
function Check-Step([string]$command, [int]$code) {
    Add-Content -Path $commandLog -Value "$command | exit=$code"
    if ($code -ne 0) { throw "$command failed ($code)" }
}
function Redact { process { ([string]$_).Replace($pw, '[redacted]') } }
function Invoke-Tests([string]$label, [string[]]$arguments, [bool]$requireNoSkip) {
    $log = Join-Path $evidence "$label.log"
    $xml = Join-Path $evidence "$label.xml"
    $pytestTemp = Join-Path ([IO.Path]::GetTempPath()) "$name-$label"
    .venv/Scripts/python.exe @arguments --basetemp $pytestTemp --junitxml $xml 2>&1 |
        Redact | Tee-Object $log | Out-Host
    $code = $LASTEXITCODE
    $cmd = ".venv/Scripts/python.exe $($arguments -join ' ') --basetemp <temp> --junitxml $label.xml"
    Add-Content $commandLog "$cmd | exit=$code"
    if (-not (Test-Path -LiteralPath $xml)) { throw "$label has no JUnit result" }
    # JUnit 也可能保存异常详情，归档前再次替换临时口令。
    $safeXml = (Get-Content -Raw -LiteralPath $xml).Replace($pw,'[redacted]')
    Set-Content -LiteralPath $xml -Value $safeXml -NoNewline -Encoding utf8
    $suite = ([xml]$safeXml).testsuites.testsuite
    $text = Get-Content -Raw -LiteralPath $log
    $notRun = [regex]::Matches($text,'NOT_RUN downgrade prohibited:').Count
    $xfailed = @($suite.testcase | Where-Object { $_.skipped.type -eq 'pytest.xfail' }).Count
    $skipped = [int]$suite.skipped - $xfailed
    $passed = [int]$suite.tests - [int]$suite.failures - [int]$suite.errors - [int]$suite.skipped
    $stats = "$label executed=$($suite.tests) passed=$passed failed=$($suite.failures) skipped=$skipped xfailed=$xfailed errors=$($suite.errors) NOT_RUN=$notRun"
    Add-Content $commandLog $stats
    Write-Host $stats
    if ($code -ne 0 -or ($requireNoSkip -and ([int]$suite.skipped -gt 0 -or $passed -eq 0))) {
        throw "$label NOT PASS. See $log"
    }
}

Push-Location $root
try {
    foreach ($var in $clear) { [Environment]::SetEnvironmentVariable($var,$null,'Process') }
    docker run --name $name --rm -d -p 127.0.0.1::5432 --tmpfs /var/lib/postgresql/data -e "POSTGRES_PASSWORD=$pw" -e POSTGRES_DB=$db pgvector/pgvector:0.8.6-pg16 2>&1 |
        Redact | Set-Content (Join-Path $evidence 'containers.log')
    Check-Step 'docker run isolated PostgreSQL (secret injected)' $LASTEXITCODE
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
    $listener.Start()
    $redisPort = $listener.LocalEndpoint.Port
    $listener.Stop()
    docker run --name $redis -d -p "127.0.0.1:${redisPort}:6379" redis:8.4.0-alpine redis-server --requirepass $pw 2>&1 |
        Redact | Add-Content (Join-Path $evidence 'containers.log')
    Check-Step 'docker run isolated Redis (secret injected)' $LASTEXITCODE
    $ready = $false
    for ($i=0; $i -lt 40; $i++) {
        docker exec $name pg_isready -h 127.0.0.1 -U postgres -d $db -q
        if ($LASTEXITCODE -eq 0) { $ready=$true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw 'isolated PostgreSQL not ready' }
    Check-Step 'docker exec pg_isready' 0
    @"
CREATE ROLE app_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE app_migrator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO app_migrator;
CREATE EXTENSION vector;
SELECT version();
SELECT extversion FROM pg_extension WHERE extname='vector';
"@ | docker exec -i $name psql -U postgres -d $db -v ON_ERROR_STOP=1 2>&1 |
        Redact | Tee-Object (Join-Path $evidence 'bootstrap.log')
    Check-Step 'docker exec psql role and pgvector bootstrap' $LASTEXITCODE
    Get-Content -Raw -Encoding utf8 deploy/compose/provision-relay-roles.sql |
        docker exec -i -e "COMPOSE_RELAY_DB_PASSWORD=$pw" $name psql -U postgres -d $db -v ON_ERROR_STOP=1 2>&1 |
        Redact | Tee-Object (Join-Path $evidence 'bootstrap.log') -Append
    Check-Step 'docker exec psql provision-relay-roles.sql' $LASTEXITCODE
    @"
CREATE ROLE baseline_reader LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE baseline_worker LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE relay_test_operator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE receipt_test_a LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE receipt_test_b LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE idem_test_a LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE idem_test_b LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
ALTER ROLE worker_dispatch_service PASSWORD '$pw';
CREATE ROLE baseline_recovery LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE baseline_grant_admin LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
CREATE ROLE closure_manager LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
GRANT principal_admin, verifier_grant_admin, provider_trust_admin TO closure_manager;
GRANT worker_recovery TO baseline_recovery;
GRANT recovery_grant_admin TO baseline_grant_admin;
CREATE ROLE permit_fixture_issuer LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
GRANT permit_command_issuer TO permit_fixture_issuer;
GRANT worker_attempt_reader TO baseline_reader;
GRANT dispatch_operator TO relay_test_operator;
GRANT worker_receipt_writer TO receipt_test_a, receipt_test_b;
GRANT worker_idempotency_writer TO idem_test_a, idem_test_b;
"@ | docker exec -i $name psql -U postgres -d $db -v ON_ERROR_STOP=1 2>&1 |
        Redact | Tee-Object (Join-Path $evidence 'bootstrap.log') -Append
    Check-Step 'docker exec psql isolated test logins' $LASTEXITCODE
    $port = (docker port $name 5432/tcp).Split(':')[-1]
    Check-Step 'docker port isolated PostgreSQL' $LASTEXITCODE
    if ($port -notmatch '^\d+$') { throw 'invalid isolated port' }
    $env:PG_BASELINE_PORT = $port
    $env:PG_BASELINE_PASSWORD = $pw
    $env:RELAY_TEST_BROKER_URL = "redis://:${pw}@127.0.0.1:${redisPort}/0"
    $env:RELAY_TEST_BAD_BROKER_URL = "redis://:rejected-fixture@127.0.0.1:${redisPort}/0"
    $env:RELAY_TEST_REDIS_CONTAINER = $redis
    $mapping = @{
        MIGRATION='app_migrator'; DATABASE='app_runtime'; ADMIN='postgres'
        DISPATCH='worker_dispatch_service'; OPERATOR='relay_test_operator'; RELAY='relay_service'
        RECEIPT_A='receipt_test_a'; RECEIPT_B='receipt_test_b'; IDEM_A='idem_test_a'; IDEM_B='idem_test_b'
    }
    foreach ($item in $mapping.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable("TASK_KERNEL_TEST_$($item.Key)_URL",
            "postgresql+asyncpg://$($item.Value):${pw}@127.0.0.1:${port}/$db", 'Process')
    }
    $env:DATABASE_MIGRATION_URL = $env:TASK_KERNEL_TEST_MIGRATION_URL
    Set-Location backend
    if ($FromPopulated18) {
        .venv/Scripts/python.exe -m alembic upgrade 20261203_18 2>&1 |
            Redact | Tee-Object (Join-Path $evidence 'migration.log') -Append
        Check-Step 'alembic upgrade 20261203_18' $LASTEXITCODE
        $env:PYTHONPATH = (Get-Location).Path + [IO.Path]::PathSeparator +
            (Join-Path (Get-Location).Path 'tests')
        foreach ($historyStep in @('seed18','seed19')) {
            if ($historyStep -eq 'seed19') {
                .venv/Scripts/python.exe -m alembic upgrade 20261203_19 2>&1 |
                    Redact | Tee-Object (Join-Path $evidence 'migration.log') -Append
                Check-Step 'alembic upgrade 20261203_19' $LASTEXITCODE
            }
            .venv/Scripts/python.exe tests/integration/authorization_history_probe.py $historyStep 2>&1 |
                Redact | Tee-Object (Join-Path $evidence "$historyStep.log")
            Check-Step "authorization_history_probe.py $historyStep" $LASTEXITCODE
        }
    }
    if ($FromPopulated18) {
        .venv/Scripts/python.exe -m alembic upgrade 20261203_20 2>&1 |
            Redact | Tee-Object (Join-Path $evidence 'migration.log') -Append
        Check-Step 'alembic upgrade 20261203_20' $LASTEXITCODE
    }
    if ($InvalidPermitHistoryOnly) {
        if (!$FromPopulated18) { throw 'Invalid history validation requires -FromPopulated18' }
        $negativeLog = Join-Path $evidence 'migration-negative.log'
        $fingerprint = @'
SELECT md5(string_agg(to_jsonb(a)::text,'|' ORDER BY tenant_id,ledger_id,generation))
FROM public.worker_side_effect_attempts a;
'@
        docker exec $name psql -U postgres -d $db -v ON_ERROR_STOP=1 -c "
            UPDATE public.agent_tasks SET cancel_requested=true
            WHERE status='RUNNING';" | Add-Content $negativeLog
        Check-Step 'mark only isolated historical Task as cancel requested' $LASTEXITCODE
        $before = docker exec $name psql -U postgres -d $db -At -v ON_ERROR_STOP=1 -c $fingerprint
        Check-Step 'hash historical Attempt before invalid forward migration' $LASTEXITCODE
        .venv/Scripts/python.exe -m alembic upgrade 20261203_21 2>&1 |
            Redact | Tee-Object $negativeLog -Append
        $negativeExit = $LASTEXITCODE
        Add-Content $commandLog "alembic upgrade 20261203_21 (expected rejection) | exit=$negativeExit"
        if ($negativeExit -eq 0 -or !(Select-String -Quiet -Path $negativeLog -Pattern 'ACTIVE_TASK_QUALIFICATION')) {
            throw 'Invalid fixture was not rejected by required historical preflight'
        }
        $after = docker exec $name psql -U postgres -d $db -At -v ON_ERROR_STOP=1 -c $fingerprint
        Check-Step 'hash historical Attempt after rejected migration' $LASTEXITCODE
        $catalog = docker exec $name psql -U postgres -d $db -At -v ON_ERROR_STOP=1 -c "
            SELECT version_num,to_regclass('public.worker_permit_commands') IS NULL,
             NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname LIKE 'permit_migration%'),
             NOT EXISTS (SELECT 1 FROM pg_attribute
              WHERE attrelid='public.worker_side_effect_attempts'::regclass AND attname='task_id'
                  AND NOT attisdropped)
            FROM public.alembic_version"
        Check-Step 'read revision, structure, temporary policy catalog' $LASTEXITCODE
        "before=$before after=$after catalog=$catalog" | Add-Content $negativeLog
        if (!$before -or $before -ne $after -or $catalog -ne '20261203_20|t|t|t') {
            throw 'Rejected forward migration left state behind'
        }
        Check-Step 'PERMIT-06 invalid migration rejected and fully rolled back' 0
        return
    }
    foreach ($alembic in @('upgrade head','current','heads')) {
        .venv/Scripts/python.exe -m alembic ($alembic.Split(' ')) 2>&1 |
            Redact | Tee-Object (Join-Path $evidence 'migration.log') -Append
        Check-Step ".venv/Scripts/python.exe -m alembic $alembic" $LASTEXITCODE
    }
    if ($FromPopulated18) {
        .venv/Scripts/python.exe tests/integration/authorization_history_probe.py head 2>&1 |
            Redact | Tee-Object (Join-Path $evidence 'head-history.log')
        Check-Step 'authorization_history_probe.py head' $LASTEXITCODE
        $seed18 = Get-Content (Join-Path $evidence 'seed18.log')
        $seed19 = Get-Content (Join-Path $evidence 'seed19.log')
        $headRows = Get-Content (Join-Path $evidence 'head-history.log')
        if ((Compare-Object $seed18 ($seed19 | Select-Object -First $seed18.Count)) -or
            (Compare-Object $seed19 $headRows)) { throw 'Historical record comparison failed' }
        Check-Step '18-19-20-head historical rows and authorization history preserved' 0
    }
    if ($ProofKeysOnly) {
        Invoke-Tests 'proof-key-tests' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_internal_proof_keys_postgres.py') $true
        return
    }
    if ($EvidenceRegistrationOnly) {
        Invoke-Tests 'evidence-registration-tests' @('-m','pytest','-p','no:cacheprovider',
            '-vv','-s',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-evidence]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-reconcile]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-handoff]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-manual]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-sealed-rejection]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-defer]',
            'tests/integration/test_execution_approval_postgres.py::test_approval_session_identity_separation_and_revocation[proof-investigate]',
            'tests/integration/test_postgresql_engineering_baseline.py::test_catalog_and_migration_head') $true
        return
    }
    if ($RecoveryEvidenceStorageOnly) {
        Invoke-Tests 'recovery-evidence-storage-tests' @('-m','pytest','-p','no:cacheprovider',
            '-vv','-s','tests/integration/test_recovery_evidence_storage_postgres.py') $true
        return
    }
    if ($ExecutionAuthorityOnly) {
        Invoke-Tests 'execution-authority-tests' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_execution_authority_postgres.py',
            'tests/integration/test_execution_approval_postgres.py') $true
        return
    }
    if ($TrustedRequestsOnly) {
        Invoke-Tests 'trusted-request-tests' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_trusted_request_postgres.py') $true
        return
    }
    if ($ConsumptionPrerequisitesOnly) {
        Invoke-Tests 'consumption-prerequisites' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_permit_consumption_prerequisites.py') $true
        return
    }
    if ($ReservationOnly) {
        Invoke-Tests 'reservation-tests' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_gateway_reservation_postgres.py') $true
        return
    }
    if ($CeleryStabilityOnly) {
        Invoke-Tests 'celery-stability' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_worker_entry_postgres.py::test_isolated_celery_worker_receives_real_relay_messages') $true
        return
    }
    $baselineFailure = $null
    try {
        Invoke-Tests 'postgresql-tests' @('-m','pytest','-p','no:cacheprovider','-vv','-s',
            'tests/integration/test_postgresql_engineering_baseline.py',
            'tests/integration/test_restricted_write_foundation.py',
            'tests/integration/test_authorization_closure.py',
            'tests/integration/test_permit_command_postgres.py',
            'tests/integration/test_gateway_reservation_postgres.py',
            'tests/integration/test_permit_consumption_prerequisites.py',
            'tests/integration/test_trusted_request_postgres.py',
            'tests/integration/test_execution_authority_postgres.py',
            'tests/integration/test_execution_approval_postgres.py',
            'tests/integration/test_recovery_evidence_storage_postgres.py',
            'tests/integration/test_internal_proof_keys_postgres.py') $true
    } catch {
        $baselineFailure = $_
    }
    $regressionFailure = $null
    try {
        Invoke-Tests 'full-pytest' @('tests/baseline_no_downgrade.py','-p','no:cacheprovider','-vv',
            '--capture=tee-sys') $false
    } catch {
        $regressionFailure = $_
    }
    .venv/Scripts/ruff.exe check 2>&1 | Redact | Tee-Object (Join-Path $evidence 'ruff.log')
    Check-Step '.venv/Scripts/ruff.exe check' $LASTEXITCODE
    .venv/Scripts/ruff.exe format --check 2>&1 |
        Redact | Tee-Object (Join-Path $evidence 'ruff.log') -Append
    Check-Step '.venv/Scripts/ruff.exe format --check' $LASTEXITCODE
    if ($baselineFailure) { throw $baselineFailure }
    if ($regressionFailure) { throw $regressionFailure }
}
finally {
    try {
        $cleanupFailed = $false
        foreach ($container in @($redis,$name)) {
            $present = docker ps -a --filter "name=^/${container}$" --format '{{.Names}}' 2>&1
            $probeCode = $LASTEXITCODE
            Add-Content $commandLog "docker ps -a (pre-cleanup $container) | exit=$probeCode"
            if ($probeCode -ne 0) { $cleanupFailed=$true; continue }
            if ($present) {
                docker rm -f -v $container 2>&1 | Redact |
                    Tee-Object (Join-Path $evidence 'cleanup.log') -Append
                $removeCode = $LASTEXITCODE
                Add-Content $commandLog "docker rm -f -v $container | exit=$removeCode"
                if ($removeCode -ne 0) { $cleanupFailed=$true }
            }
            $remaining = docker ps -a --filter "name=^/${container}$" --format '{{.Names}}' 2>&1
            $verifyCode = $LASTEXITCODE
            Add-Content $commandLog "docker ps -a (post-cleanup $container) | exit=$verifyCode"
            if ($verifyCode -ne 0 -or $remaining) { $cleanupFailed=$true }
            else { Add-Content (Join-Path $evidence 'cleanup.log') "verified absent: $container" }
        }
        if ($cleanupFailed) {
            Add-Content (Join-Path $evidence 'cleanup.log') 'FAILED: temporary container cleanup not verified'
            throw "Temporary container cleanup not verified for run $runId"
        }
    } finally {
        foreach ($var in $names) {
            if ($null -eq $saved[$var]) {
                [Environment]::SetEnvironmentVariable($var,[NullString]::Value,'Process')
            } else {
                [Environment]::SetEnvironmentVariable($var,$saved[$var],'Process')
            }

        }
        $restoreFailures = @($names | Where-Object {
            ![object]::Equals([Environment]::GetEnvironmentVariable($_,'Process'),$saved[$_])
        })
        if ($restoreFailures) { throw "Environment restoration failed for $($restoreFailures -join ', ')" }
        Add-Content $commandLog "Process environment restored and verified (values omitted)"
        Pop-Location
    }
}
