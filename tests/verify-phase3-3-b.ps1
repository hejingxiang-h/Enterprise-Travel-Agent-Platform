# 使用 PowerShell 7，从任意目录启动独立的 PostgreSQL 和 Redis 验收。
# 需要 Docker 和已安装后端开发依赖的 backend/.venv。
param([switch]$WorkerEntry, [switch]$WorkerReceipt, [switch]$IdempotencyRegistry, [switch]$SideEffectFoundation, [switch]$OperationIntent, [switch]$SideEffectRepository, [switch]$AttemptRead,
      [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$EvidenceRun)

$root = Split-Path -Parent $PSScriptRoot
if ($AttemptRead) { $SideEffectRepository = $true }
if ($SideEffectRepository) { $OperationIntent = $true }
if ($OperationIntent) { $SideEffectFoundation = $true }
if ($SideEffectFoundation) {
 $WorkerEntry = $true
 $WorkerReceipt = $true
 $IdempotencyRegistry = $true
}
$stage = if ($AttemptRead) { 'PHASE3_3_C_3_2_B_2_2_2' } elseif ($SideEffectRepository) { 'PHASE3_3_C_3_2_B_2_2_1' } elseif ($OperationIntent) { 'PHASE3_3_C_3_2_B_2_1' } elseif ($SideEffectFoundation) { 'PHASE3_3_C_3_2_B_1' } elseif ($IdempotencyRegistry) { 'PHASE3_3_C_3_1' } elseif ($WorkerReceipt) { 'PHASE3_3_C_2' } elseif ($WorkerEntry) { 'PHASE3_3_C_1' } else { 'PHASE3_3_B' }
$evidence = Join-Path $root "docs/reviews/${stage}_EVIDENCE"
if ($EvidenceRun) { $evidence = Join-Path $evidence $EvidenceRun }
$null = New-Item -ItemType Directory -Path $evidence -Force
$pytestTemp = Join-Path ([IO.Path]::GetTempPath()) ('relay-pytest-'+[guid]::NewGuid().ToString('N'))
Set-Location $root
$ErrorActionPreference='Stop'
$name='travel-relay-schema-'+[guid]::NewGuid().ToString('N').Substring(0,8)
$pw=[guid]::NewGuid().ToString('N')
docker run --name $name --rm -d -p 127.0.0.1::5432 --tmpfs /var/lib/postgresql/data -e "POSTGRES_PASSWORD=$pw" -e POSTGRES_DB=relay_test_verify pgvector/pgvector:0.8.6-pg16 | Out-Null
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$redisName=$name+'-redis'
try {
 $probePort = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
 $probePort.Start()
 $fixedRedisPort = $probePort.LocalEndpoint.Port
 $probePort.Stop()
 # Redis 停止并重启时保持同一绑定端口，避免把动态端口换址误当作服务故障。
 docker run --name $redisName -d -p "127.0.0.1:${fixedRedisPort}:6379" redis:8.4.0-alpine redis-server --requirepass $pw | Out-Null
 if ($LASTEXITCODE) { throw 'Redis bootstrap failed' }
 $redisPort=(docker port $redisName 6379/tcp).Split(':')[-1]
 $env:RELAY_TEST_BROKER_URL="redis://:${pw}@127.0.0.1:${redisPort}/0"
 $env:RELAY_TEST_BAD_BROKER_URL="redis://:rejected-fixture@127.0.0.1:${redisPort}/0"
 $env:RELAY_TEST_REDIS_CONTAINER=$redisName
 for ($i=0; $i -lt 40; $i++) {
  docker exec $name pg_isready -h 127.0.0.1 -U postgres -d relay_test_verify -q
  if ($LASTEXITCODE -eq 0) { break }
  Start-Sleep -Milliseconds 500
 }
 @"
 CREATE ROLE app_runtime LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
 CREATE ROLE app_migrator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '$pw';
 REVOKE CREATE ON SCHEMA public FROM PUBLIC;
 GRANT USAGE, CREATE ON SCHEMA public TO app_migrator;
 CREATE EXTENSION vector;
 SELECT version();
 SELECT extversion FROM pg_extension WHERE extname='vector';
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'PostgreSQL bootstrap failed' }
 Get-Content -Raw -Encoding UTF8 deploy/compose/provision-relay-roles.sql | docker exec -i -e "COMPOSE_RELAY_DB_PASSWORD=$pw" $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'Relay role bootstrap failed' }
 "ALTER ROLE worker_dispatch_service PASSWORD '$pw';" | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'Dispatch credential bootstrap failed' }
 "CREATE ROLE relay_test_operator LOGIN PASSWORD '$pw'; GRANT dispatch_operator TO relay_test_operator;" | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'Manual operator credential bootstrap failed' }
 $port=(docker port $name 5432/tcp).Split(':')[-1]
 $env:DATABASE_MIGRATION_URL="postgresql+asyncpg://app_migrator:${pw}@127.0.0.1:${port}/relay_test_verify"
 $env:TASK_KERNEL_TEST_MIGRATION_URL=$env:DATABASE_MIGRATION_URL
 $env:TASK_KERNEL_TEST_DATABASE_URL="postgresql+asyncpg://app_runtime:${pw}@127.0.0.1:${port}/relay_test_verify"
 $env:TASK_KERNEL_TEST_RELAY_URL="postgresql+asyncpg://relay_service:${pw}@127.0.0.1:${port}/relay_test_verify"
 $env:TASK_KERNEL_TEST_DISPATCH_URL="postgresql+asyncpg://worker_dispatch_service:${pw}@127.0.0.1:${port}/relay_test_verify"
 $env:TASK_KERNEL_TEST_OPERATOR_URL="postgresql+asyncpg://relay_test_operator:${pw}@127.0.0.1:${port}/relay_test_verify"
 $env:TASK_KERNEL_TEST_ADMIN_URL="postgresql+asyncpg://postgres:${pw}@127.0.0.1:${port}/relay_test_verify"
 if ($WorkerReceipt) {
  @"
  CREATE ROLE receipt_test_a LOGIN PASSWORD '$pw';
  CREATE ROLE receipt_test_b LOGIN PASSWORD '$pw';
  GRANT worker_receipt_writer TO receipt_test_a, receipt_test_b;
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Receipt role bootstrap failed' }
  $env:TASK_KERNEL_TEST_RECEIPT_A_URL="postgresql+asyncpg://receipt_test_a:${pw}@127.0.0.1:${port}/relay_test_verify"
  $env:TASK_KERNEL_TEST_RECEIPT_B_URL="postgresql+asyncpg://receipt_test_b:${pw}@127.0.0.1:${port}/relay_test_verify"
 }
 if ($IdempotencyRegistry) {
  @"
  CREATE ROLE idem_test_a LOGIN PASSWORD '$pw';
  CREATE ROLE idem_test_b LOGIN PASSWORD '$pw';
  GRANT worker_idempotency_writer TO idem_test_a, idem_test_b;
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Registry role provisioning failed' }
  $env:TASK_KERNEL_TEST_IDEM_A_URL="postgresql+asyncpg://idem_test_a:${pw}@127.0.0.1:${port}/relay_test_verify"
  $env:TASK_KERNEL_TEST_IDEM_B_URL="postgresql+asyncpg://idem_test_b:${pw}@127.0.0.1:${port}/relay_test_verify"
 }
 if ($SideEffectFoundation) {
  @"
  CREATE ROLE ledger_config_test LOGIN PASSWORD '$pw';
  CREATE ROLE ledger_gateway_test LOGIN PASSWORD '$pw';
  GRANT gateway_principal_admin TO ledger_config_test;
  GRANT worker_gateway_executor TO ledger_gateway_test;
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Ledger roles bootstrap failed' }
  $env:TASK_KERNEL_TEST_LEDGER_ADMIN_URL="postgresql+asyncpg://ledger_config_test:${pw}@127.0.0.1:${port}/relay_test_verify"
  $env:TASK_KERNEL_TEST_LEDGER_GATEWAY_URL="postgresql+asyncpg://ledger_gateway_test:${pw}@127.0.0.1:${port}/relay_test_verify"
 }
 if ($OperationIntent) {
  @"
  CREATE ROLE intent_test_a LOGIN PASSWORD '$pw';
  GRANT worker_intent_writer TO intent_test_a;
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Intent role bootstrap failed' }
  $env:TASK_KERNEL_TEST_INTENT_URL="postgresql+asyncpg://intent_test_a:${pw}@127.0.0.1:${port}/relay_test_verify"
 }
 if ($SideEffectRepository) {
  @"
  GRANT worker_ledger_writer TO intent_test_a;
"@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Ledger repository role bootstrap failed' }
  "GRANT worker_attempt_reader TO intent_test_a, idem_test_b;" | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
  if ($LASTEXITCODE) { throw 'Attempt reader role bootstrap failed' }
  $env:TASK_KERNEL_TEST_LEDGER_REPOSITORY_URL=$env:TASK_KERNEL_TEST_INTENT_URL
 }
 Set-Location backend
 .venv/Scripts/ruff.exe check 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'ruff.log') -Append
 if ($LASTEXITCODE) { throw 'Ruff checks failed' }
 .venv/Scripts/ruff.exe format --check 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'ruff.log') -Append
 if ($LASTEXITCODE) { throw 'Ruff formatting failed' }
 .venv/Scripts/python.exe -m alembic upgrade 20261203_03
 if ($LASTEXITCODE) { throw 'Migration command failed' }
 .venv/Scripts/python.exe -m alembic current 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
 if ($LASTEXITCODE) { throw 'Baseline migration failed' }
 @'
 WITH fixture AS (
    INSERT INTO tenants (id,name,status)
    SELECT gen_random_uuid(),'historical duplicate fixture','ACTIVE'
    FROM generate_series(1,2) RETURNING id
 )
 INSERT INTO outbox_events(tenant_id,id,kind,aggregate_type,aggregate_id,
     event_key,schema_version,payload)
 SELECT id, '00000000-0000-4000-8000-000000000001'::uuid, 'audit.fixture', 'AUDIT',
    id, 'fixture', 1, jsonb_build_object(
        'event_id','00000000-0000-4000-8000-000000000001',
        'event_type','audit.fixture','aggregate_type','AUDIT','aggregate_id',id,'schema_version',1)
 FROM fixture;
'@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'Historical conflict fixture failed' }
 $conflictLog = .venv/Scripts/python.exe -m alembic upgrade 20261203_04 2>&1
 $failedAsExpected = $LASTEXITCODE -ne 0 -and
     ($conflictLog | Out-String).Contains('Duplicate outbox event IDs require manual reconciliation')
 $conflictLog | ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
     Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
 if (-not $failedAsExpected) { throw 'Historical duplicate guard did not block migration' }
 @'
 DELETE FROM outbox_events
 WHERE id='00000000-0000-4000-8000-000000000001'::uuid AND kind='audit.fixture';
'@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1
 if ($LASTEXITCODE) { throw 'Could not clear isolated conflict fixture' }
 .venv/Scripts/python.exe -m alembic upgrade head
 if ($LASTEXITCODE) { throw 'Migration command failed' }
 .venv/Scripts/python.exe -m alembic current 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
 if ($LASTEXITCODE) { throw 'Schema migration failed' }
 .venv/Scripts/python.exe -m alembic downgrade 20261203_03
 if ($LASTEXITCODE) { throw 'Migration command failed' }
 .venv/Scripts/python.exe -m alembic current 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
 if ($LASTEXITCODE) { throw 'Schema downgrade failed' }
 .venv/Scripts/python.exe -m alembic upgrade head
 if ($LASTEXITCODE) { throw 'Migration command failed' }
 .venv/Scripts/python.exe -m alembic current 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
 if ($LASTEXITCODE) { throw 'Schema re-upgrade failed' }
 if ($WorkerReceipt) {
  foreach ($revision in @('20261203_12', '20261203_13')) {
   $direction = if ($revision -eq '20261203_12') { 'downgrade' } else { 'upgrade' }
   "Receipt migration: $direction $revision" |
       Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
   .venv/Scripts/python.exe -m alembic $direction $revision 2>&1 |
       ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
       Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
   if ($LASTEXITCODE) { throw 'Receipt exact revision migration failed' }
   $actual = .venv/Scripts/python.exe -m alembic current
   if ($LASTEXITCODE -or -not ($actual -match "^$revision")) {
    throw 'Unexpected Receipt migration revision'
   }
   $actual | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
  }
 }
 if ($IdempotencyRegistry) {
  "Registry migration: downgrade to 20261203_13, then upgrade to 20261203_14" |
      Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
  .venv/Scripts/python.exe -m alembic downgrade 20261203_13
  if ($LASTEXITCODE) { throw 'Registry downgrade failed' }
  .venv/Scripts/python.exe -m alembic current | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
  if ($LASTEXITCODE) { throw 'Registry baseline version check failed' }
  .venv/Scripts/python.exe -m alembic upgrade 20261203_14
  if ($LASTEXITCODE) { throw 'Registry upgrade failed' }
  .venv/Scripts/python.exe -m alembic current | Tee-Object -FilePath (Join-Path $evidence 'migration.log') -Append
  if ($LASTEXITCODE) { throw 'Registry upgraded version check failed' }
 }
 .venv/Scripts/python.exe -m pytest -p no:cacheprovider --basetemp $pytestTemp -vv --capture=tee-sys 2>&1 | ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } | Tee-Object -FilePath (Join-Path $evidence 'pytest.log') -Append
 if ($LASTEXITCODE) { throw 'PostgreSQL or Redis regression failed' }
 .venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/integration/test_relay_publisher_redis.py -vv 2>&1 | ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } | Tee-Object -FilePath (Join-Path $evidence 'redis.log') -Append
 if ($LASTEXITCODE) { throw 'Redis evidence run failed' }
 if ($WorkerReceipt) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-receipt" tests/integration/test_worker_receipt_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'receipt-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Receipt PostgreSQL evidence run failed' }
 }
 if ($IdempotencyRegistry) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-idempotency" tests/integration/test_worker_idempotency_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'idempotency-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Registry PostgreSQL evidence run failed' }
 }
 if ($SideEffectFoundation) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-ledger" tests/integration/test_side_effect_foundation_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'side-effect-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Ledger PostgreSQL evidence run failed' }
 }
 if ($OperationIntent) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-intent" tests/integration/test_operation_intent_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'operation-intent-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Intent PostgreSQL evidence run failed' }
 }
 if ($SideEffectRepository) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-ledger-repo" tests/integration/test_worker_side_effect_repository_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'ledger-repository-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Ledger repository PostgreSQL evidence run failed' }
 }
 if ($AttemptRead) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-attempt" tests/integration/test_worker_side_effect_attempt_postgres.py 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'attempt-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Attempt PostgreSQL evidence run failed' }
 }
 if ($WorkerEntry) {
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-locator" tests/integration/test_worker_entry_postgres.py -k locator_roles 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'worker-postgresql.log') -Append
  if ($LASTEXITCODE) { throw 'Worker PostgreSQL evidence run failed' }
  .venv/Scripts/python.exe -m pytest -p no:cacheprovider -vv -s --basetemp "${pytestTemp}-celery" tests/integration/test_worker_entry_postgres.py -k 'isolated_celery or real_broker_instance' 2>&1 |
      ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } |
      Tee-Object -FilePath (Join-Path $evidence 'worker-celery.log') -Append
  if ($LASTEXITCODE) { throw 'Worker Celery evidence run failed' }
 }
 @'
 BEGIN;
 SELECT relname,relrowsecurity,relforcerowsecurity FROM pg_class
 WHERE relname IN ('outbox_events','outbox_publish_attempts','relay_operator_bindings',
     'relay_requeue_approvals','relay_requeue_receipt_checks','relay_requeue_audit') ORDER BY relname;
 SELECT rolname,rolcanlogin,rolsuper,rolbypassrls FROM pg_roles
 WHERE rolname IN ('app_runtime','relay_function_owner','relay_resolver_owner',
     'relay_service','worker_dispatch_service','dispatch_operator','relay_test_operator')
 ORDER BY rolname;
 SELECT has_function_privilege('dispatch_operator',
     'dispatch_api.requeue_failed(uuid,uuid,text,uuid,uuid)','EXECUTE') AS operator_exec,
     has_function_privilege('relay_service',
     'dispatch_api.requeue_failed(uuid,uuid,text,uuid,uuid)','EXECUTE') AS relay_exec,
     has_table_privilege('dispatch_operator','outbox_events','UPDATE') AS operator_update;
 SELECT has_function_privilege('app_runtime','dispatch_api.resolve_outbox(uuid)','EXECUTE')
     AS runtime_resolver,
     has_function_privilege('relay_service','dispatch_api.resolve_outbox(uuid)','EXECUTE')
     AS relay_resolver,
     has_function_privilege('worker_dispatch_service','dispatch_api.resolve_outbox(uuid)','EXECUTE')
     AS worker_resolver;
 SET LOCAL ROLE relay_function_owner;
 DO $$
 DECLARE ev record; audit_id uuid := gen_random_uuid();
 BEGIN
   IF (SELECT count(DISTINCT tenant_id) FROM outbox_events) < 2 THEN
      RAISE EXCEPTION 'Function owner cannot see both test tenants';
   END IF;
   SELECT tenant_id,id INTO STRICT ev FROM outbox_events e WHERE NOT EXISTS (SELECT 1 FROM outbox_publish_attempts a WHERE a.tenant_id=e.tenant_id AND a.event_id=e.id) LIMIT 1;
   INSERT INTO outbox_publish_attempts (tenant_id,attempt_id,event_id,claim_token,budget_cycle,attempt_no,status,budget_state)
   VALUES (ev.tenant_id,audit_id,ev.id,gen_random_uuid(),0,1,'RESERVED','HELD');
   BEGIN
      UPDATE outbox_publish_attempts SET status='FINALIZED',budget_state='SPENT',
         publish_started_at=clock_timestamp(),finalized_at=clock_timestamp(),publish_result='PUBLISHED' WHERE attempt_id=audit_id;
      RAISE EXCEPTION 'illegal transition accepted';
   EXCEPTION WHEN check_violation THEN NULL;
   END;
   UPDATE outbox_publish_attempts SET status='STARTED',publish_started_at=clock_timestamp() WHERE attempt_id=audit_id;
   UPDATE outbox_publish_attempts SET status='FINALIZED',budget_state='SPENT',
      publish_result='PUBLISHED',finalized_at=clock_timestamp() WHERE attempt_id=audit_id;
   BEGIN
      UPDATE outbox_publish_attempts SET confirm_retry_count=1 WHERE attempt_id=audit_id;
      RAISE EXCEPTION 'finalized history mutation accepted';
   EXCEPTION WHEN check_violation THEN NULL;
   END;
 END;
 $$;
 RESET ROLE;
 SET LOCAL ROLE relay_service;
 DO $$
 BEGIN
   BEGIN
      UPDATE outbox_events SET status='FAILED';
      RAISE EXCEPTION 'Relay direct update allowed';
   EXCEPTION WHEN insufficient_privilege THEN NULL;
   END;
   BEGIN
      PERFORM status FROM outbox_publish_attempts;
      RAISE EXCEPTION 'Relay direct attempt select allowed';
   EXCEPTION WHEN insufficient_privilege THEN NULL;
   END;
 END;
 $$;
 ROLLBACK;
'@ | docker exec -i $name psql -U postgres -d relay_test_verify -v ON_ERROR_STOP=1 2>&1 | ForEach-Object { ([string]$_).Replace($pw, '[redacted]') } | Tee-Object -FilePath (Join-Path $evidence 'postgresql.log') -Append
 if ($LASTEXITCODE) { throw 'State transition checks failed' }
 docker logs $name 2>&1 | Select-String -SimpleMatch 'relay_manual_requeued' |
     Tee-Object -FilePath (Join-Path $evidence 'postgresql.log') -Append
} finally {
 docker stop $name | Out-Null
 docker rm -f -v $redisName | Out-Null
}
