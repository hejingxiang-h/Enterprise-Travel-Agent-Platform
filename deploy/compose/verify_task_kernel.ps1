param([Parameter(Mandatory)][string]$EvidenceDirectory)
$ErrorActionPreference = 'Stop'
$evidence = (New-Item -ItemType Directory -Force -Path $EvidenceDirectory).FullName
$database = 'task_kernel_test_' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$image = 'enterprise-travel-task-kernel-test:3.2'
function Check([string]$Name) {
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit $LASTEXITCODE" }
}
Push-Location (Join-Path $PSScriptRoot '../..')
try {
    # 只读取所需凭据。连接串通过环境传递，禁止写入证据。
    $secrets = @{}
    foreach ($line in Get-Content -LiteralPath .env) {
        if ($line -match '^(COMPOSE_APP_(?:RUNTIME|MIGRATOR)_PASSWORD)=(.+)$') {
            $secrets[$Matches[1]] = [uri]::EscapeDataString($Matches[2])
        }
    }
    if ($secrets.Count -ne 2) { throw 'Missing Compose role credentials' }
    $env:TASK_KERNEL_TEST_DATABASE_URL = "postgresql+asyncpg://app_runtime:$($secrets.COMPOSE_APP_RUNTIME_PASSWORD)@postgres/$database"
    $env:TASK_KERNEL_TEST_MIGRATION_URL = "postgresql+asyncpg://app_migrator:$($secrets.COMPOSE_APP_MIGRATOR_PASSWORD)@postgres/$database"
    $env:DATABASE_MIGRATION_URL = $env:TASK_KERNEL_TEST_MIGRATION_URL
    @'
FROM ghcr.io/astral-sh/uv:0.13.12 AS uv
FROM python:3.13.12-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /dependencies
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --extra dev --no-install-project
ENV PATH="/dependencies/.venv/bin:${PATH}"
'@ | docker build -q -t $image -f - backend
    Check 'Test image build'
    docker compose exec -T postgres createdb -U postgres $database
    Check 'Isolated database creation'
    try {
        # DBA 预置 pgvector，业务迁移由项目原有的普通迁移角色执行。
        docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d $database -c 'CREATE EXTENSION vector' -c 'GRANT USAGE,CREATE ON SCHEMA public TO app_migrator; GRANT USAGE ON SCHEMA public TO app_runtime; REVOKE CREATE ON SCHEMA public FROM PUBLIC'
        Check 'Database provisioning'
        $postgres = docker compose ps -q postgres
        Check 'PostgreSQL discovery'
        $network = docker inspect $postgres --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}'
        Check 'PostgreSQL network discovery'
        $source = (Resolve-Path backend).Path
        @'
set -eu
mkdir /tmp/work
cp -r /src/app /src/tests /src/migrations /src/alembic.ini /src/pyproject.toml /tmp/work/
cd /tmp/work
date -u
python --version
echo 'alembic upgrade head -> current -> downgrade 20261203_02 -> upgrade head -> downgrade 20261202_01 -> upgrade head'
alembic upgrade head
alembic current
alembic downgrade 20261203_02
alembic upgrade head
alembic downgrade 20261202_01
alembic upgrade head
alembic current
alembic check
echo 'python -m pytest -ra -s'
python -m pytest -ra -s
echo 'Checking downgrade data-loss guard with populated fixture tables'
if alembic downgrade 20261202_01 >/tmp/downgrade-guard.log 2>&1; then
  echo 'Unexpected downgrade of populated database' >&2
  exit 1
fi
grep -F 'Outbox downgrade requires an empty table' /tmp/downgrade-guard.log | head -1
grep -qF 'Outbox downgrade requires an empty table' /tmp/downgrade-guard.log
alembic current
echo 'ruff check . && ruff format --check .'
ruff check .
ruff format --check .
'@ | docker run --rm -i --network $network --mount "type=bind,source=$source,target=/src,readonly" -e TASK_KERNEL_TEST_DATABASE_URL -e TASK_KERNEL_TEST_MIGRATION_URL -e DATABASE_MIGRATION_URL $image sh -c "tr -d '\015' | sh" 2>&1 | Tee-Object -FilePath (Join-Path $evidence 'integration.log')
        Check 'Migration and integration tests'
        @'
SELECT version();
TABLE alembic_version;
SELECT c.relname, pg_get_userbyid(c.relowner) AS owner, c.relrowsecurity, c.relforcerowsecurity
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relname IN
 ('tenants','users','agents','agent_sessions','agent_tasks','agent_task_events','outbox_events') ORDER BY 1;
SELECT conrelid::regclass, conname, pg_get_constraintdef(oid)
  FROM pg_constraint WHERE conrelid IN
 ('tenants'::regclass,'users'::regclass,'agents'::regclass,'agent_sessions'::regclass,
  'agent_tasks'::regclass,'agent_task_events'::regclass,'outbox_events'::regclass) ORDER BY 1,2;
SELECT tablename,indexname,indexdef FROM pg_indexes
 WHERE schemaname='public' AND tablename IN ('agent_tasks','agent_task_events','outbox_events')
 ORDER BY 1,2;
SELECT tablename,policyname,qual,with_check FROM pg_policies WHERE schemaname='public' ORDER BY 1,2;
SELECT rolname,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb FROM pg_roles
 WHERE rolname IN ('app_runtime','app_migrator') ORDER BY rolname;
SELECT grantee,table_name,privilege_type FROM information_schema.role_table_grants
 WHERE grantee='app_runtime' AND table_name IN ('agent_tasks','agent_task_events','outbox_events')
 ORDER BY 2,3;
SELECT grantee,column_name,privilege_type FROM information_schema.column_privileges
 WHERE grantee='app_runtime' AND table_name='outbox_events' AND privilege_type='INSERT' ORDER BY 2;
'@ | docker compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d $database | Tee-Object -FilePath (Join-Path $evidence 'postgresql.log')
        Check 'PostgreSQL catalog evidence'
    } finally {
        docker compose exec -T postgres dropdb -U postgres $database
        Check 'Isolated database cleanup'
    }
} finally {
    Remove-Item Env:TASK_KERNEL_TEST_DATABASE_URL,Env:TASK_KERNEL_TEST_MIGRATION_URL,Env:DATABASE_MIGRATION_URL -ErrorAction SilentlyContinue
    Pop-Location
}
