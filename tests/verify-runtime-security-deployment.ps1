# 只操作独立 Compose project、一次性凭据及卷。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8)
$project = "travel-runtime-audit-$runId"
$image = "enterprise-travel-runtime-audit:$runId"
$e = Join-Path $root "docs/reviews/PHASE_B_2_2_2_1_1_EVIDENCE/runs/$runId"
New-Item -ItemType Directory $e -Force | Out-Null
$overlay = Join-Path $e 'compose-verification.yaml'
@"
services:
  backend:
    image: $image
  worker:
    image: $image
  beat:
    image: $image
    environment:
      CELERY_HEALTH_INTERVAL: "3"
  relay:
    image: $image
  migrate:
    image: $image
"@ | Set-Content -Encoding utf8 $overlay
$compose = @('compose','-p',$project,'-f','compose.yaml','-f',$overlay,'--profile','relay-test')
$secrets = @('COMPOSE_POSTGRES_PASSWORD','COMPOSE_APP_RUNTIME_PASSWORD','COMPOSE_APP_MIGRATOR_PASSWORD',
    'COMPOSE_RELAY_DB_PASSWORD','COMPOSE_REDIS_PASSWORD','RUNTIME_AUDIT_DISPATCH_PASSWORD')
$variables = $secrets + @('COMPOSE_DISABLE_ENV_FILE','COMPOSE_DB_NAME','CELERY_DEPLOYMENT_PROBE')
$saved=@{}
$values=@{}
foreach($key in $variables){ $saved[$key]=[Environment]::GetEnvironmentVariable($key,'Process') }
$commands=Join-Path $e 'commands.log'
$probes=Join-Path $e 'runtime-probes.log'
function Redact {
    process {
        $line=[string]$_
        foreach($secret in $values.Values){ $line=$line.Replace($secret,'[redacted]') }
        $line
    }
}
function Checked([string]$label,[int]$code){
    Add-Content $commands "$label | exit=$code"
    if($code -ne 0){ throw "$label failed ($code)" }
}
Push-Location $root
try {
    foreach($key in $secrets){
        $values[$key]=[guid]::NewGuid().ToString('N')
        [Environment]::SetEnvironmentVariable($key,$values[$key],'Process')
    }
    $env:COMPOSE_DISABLE_ENV_FILE='1'
    $env:COMPOSE_DB_NAME='relay_test_runtime_security'
    $env:CELERY_DEPLOYMENT_PROBE='true'
    @"
FROM enterprise-travel-backend:2.6
COPY app /app/app
COPY migrations /app/migrations
COPY alembic.ini docker-entrypoint.py /app/
"@ | docker build --pull=false --tag $image -f - backend 2>&1 |
        Redact | Tee-Object (Join-Path $e 'image-build.log')
    Checked 'docker build audited repository sources over cached runtime dependencies' $LASTEXITCODE
    docker @compose config --quiet 2>&1 | Redact | Tee-Object (Join-Path $e 'compose.log')
    Checked 'docker compose config --quiet' $LASTEXITCODE
    docker @compose up -d --no-build --wait --wait-timeout 120 backend worker beat relay 2>&1 |
        Redact | Tee-Object (Join-Path $e 'compose.log') -Append
    Checked 'docker compose up --wait backend worker beat relay plus dependencies' $LASTEXITCODE
    docker @compose ps -a 2>&1 | Redact | Tee-Object (Join-Path $e 'compose.log') -Append
    Checked 'docker compose ps -a' $LASTEXITCODE

    foreach($service in @('worker','beat')){
        $id=docker @compose ps -q $service
        Checked "docker compose ps -q $service" $LASTEXITCODE
        $keys=docker inspect --format '{{range .Config.Env}}{{println (index (split . "=") 0)}}{{end}}' $id
        Checked "docker inspect $service keys only" $LASTEXITCODE
        if($keys -match '^(DATABASE_URL|DATABASE_MIGRATION_URL|RELAY_DATABASE_URL|WORKER_ENTRY_DATABASE_URL|COMPOSE_.*DB.*PASSWORD|COMPOSE_APP_.*PASSWORD|PGPASSWORD|PGPASSFILE|POSTGRES_PASSWORD)(?:_FILE)?$'){
            throw "$service has database configuration in Docker Env"
        }
        $networks=docker inspect --format '{{range $key, $value := .NetworkSettings.Networks}}{{println $key}}{{end}}' $id
        Checked "docker inspect $service network names" $LASTEXITCODE
        if(($networks | Where-Object { $_ }) -join ',' -ne "${project}_queue"){ throw "$service is not queue-only" }
        $mounts=docker inspect --format '{{range .Mounts}}{{println .Destination}}{{end}}' $id
        Checked "docker inspect $service mount destinations" $LASTEXITCODE
        if(($service -eq 'worker' -and ($mounts | Where-Object {$_})) -or
            ($service -eq 'beat' -and ($mounts | Where-Object {$_ -and $_ -ne '/app/.celery'}))){
            throw "$service has an unexpected mount"
        }
        "$service Docker Env: database_absent=true; queue_only=true; approved_mounts_only=true" |
            Tee-Object $probes -Append
    }

    @"
ALTER ROLE worker_dispatch_service PASSWORD '$($values.RUNTIME_AUDIT_DISPATCH_PASSWORD)';
INSERT INTO public.tenants(id,name,status)
VALUES ('10000000-0000-0000-0000-000000000001','runtime audit','ACTIVE');
INSERT INTO public.users(tenant_id,id,subject,status)
VALUES ('10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000002','runtime-audit','ACTIVE');
INSERT INTO public.agents(tenant_id,id,code,version,graph_ref,status)
VALUES ('10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000003','audit',1,'fixture','PUBLISHED');
INSERT INTO public.agent_sessions(tenant_id,id,user_id,status)
VALUES ('10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000004','10000000-0000-0000-0000-000000000002','ACTIVE');
INSERT INTO public.agent_tasks(tenant_id,id,actor_id,agent_id,session_id,thread_id,status,version,deadline,input_ref,version_snapshot)
VALUES ('10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000005','10000000-0000-0000-0000-000000000002','10000000-0000-0000-0000-000000000003','10000000-0000-0000-0000-000000000004','audit','PENDING',1,now()+interval '1 hour','fixture','{}');
"@ | docker @compose exec -T postgres psql -U postgres -d $env:COMPOSE_DB_NAME -v ON_ERROR_STOP=1 2>&1 |
        Redact | Tee-Object $probes -Append
    Checked 'isolated fixtures and existing dispatch LOGIN ephemeral password' $LASTEXITCODE
    $probe=Get-Content -Raw -Encoding utf8 backend/tests/deployment_runtime_probe.py
    foreach($service in @('worker','beat','relay','backend')){
        $probe | docker @compose exec -T $service python - $service 2>&1 |
            Redact | Tee-Object $probes -Append
        Checked "docker compose exec $service live probe" $LASTEXITCODE
    }
    # 仅向验证子进程注入专用登录密码，不注入普通 Worker。
    $probe | docker @compose exec -T -e "RUNTIME_AUDIT_DISPATCH_PASSWORD=$($values.RUNTIME_AUDIT_DISPATCH_PASSWORD)" backend python - dispatch 2>&1 |
        Redact | Tee-Object $probes -Append
    Checked 'docker compose exec dedicated LOGIN ACL probe (redacted)' $LASTEXITCODE
    $role=docker @compose exec -T postgres psql -U postgres -d $env:COMPOSE_DB_NAME -At -c "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename='relay_service')" 2>&1 | Redact
    Checked 'pg_stat_activity verifies relay_service' $LASTEXITCODE
    if($role.Trim() -ne 't'){ throw 'Relay dedicated role session not observed' }
    'POSTGRES actual relay_service session present' | Tee-Object $probes -Append
    docker @compose logs --no-color --tail 100 backend worker beat relay migrate 2>&1 |
        Redact | Tee-Object (Join-Path $e 'services.log') | Out-Host
    Checked 'docker compose logs (redacted)' $LASTEXITCODE
    if(-not (Select-String -Quiet -Path (Join-Path $e 'services.log') -Pattern 'Scheduler: Sending due task')){
        throw 'Beat did not record its existing periodic task'
    }
}
finally {
    try {
        if($project -notmatch '^travel-runtime-audit-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}$'){
            throw 'Unexpected Compose project scope'
        }
        $serviceLog = Join-Path $e 'services.log'
        if (-not (Test-Path -LiteralPath $serviceLog)) {
            docker @compose logs --no-color --tail 100 backend worker beat relay migrate 2>&1 |
                Redact | Set-Content $serviceLog
            Add-Content $commands "docker compose logs (failure diagnostics) | exit=$LASTEXITCODE"
        }
        docker @compose down --volumes --remove-orphans 2>&1 |
            Redact | Tee-Object (Join-Path $e 'cleanup.log')
        Checked 'docker compose down --volumes (unique isolated project only)' $LASTEXITCODE
        $remaining=docker ps -a -q --filter "label=com.docker.compose.project=$project"
        Checked 'Docker container cleanup verification' $LASTEXITCODE
        $volumes=docker volume ls -q --filter "label=com.docker.compose.project=$project"
        Checked 'Docker volume cleanup verification' $LASTEXITCODE
        if($remaining -or $volumes){ throw 'Isolated Compose cleanup incomplete' }
        'verified no isolated containers or volumes remain' | Add-Content (Join-Path $e 'cleanup.log')
    } finally {
        foreach($key in $variables){ [Environment]::SetEnvironmentVariable($key,$saved[$key],'Process') }
        Pop-Location
    }
}
