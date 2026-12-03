# 在随机 Compose 项目名及独立镜像下验证 Relay，退出后回收容器与网络。
param([switch]$ShutdownMatrix)

Set-Location (Split-Path -Parent $PSScriptRoot)
$ErrorActionPreference='Stop'
$project='relay-audit-'+[guid]::NewGuid().ToString('N').Substring(0,8)
$override=Join-Path (Get-Location) ('.relay-audit-'+$project+'.yaml')
$markers=Join-Path (Get-Location) ('.relay-shutdown-'+$project)
$env:COMPOSE_DB_NAME='relay_test_compose'
$env:COMPOSE_POSTGRES_PASSWORD=[guid]::NewGuid().ToString('N')
$env:COMPOSE_APP_RUNTIME_PASSWORD=[guid]::NewGuid().ToString('N')
$env:COMPOSE_APP_MIGRATOR_PASSWORD=[guid]::NewGuid().ToString('N')
$env:COMPOSE_RELAY_DB_PASSWORD=[guid]::NewGuid().ToString('N')
$env:COMPOSE_REDIS_PASSWORD=[guid]::NewGuid().ToString('N')
@"
services:
  backend:
    image: ${project}:test
  migrate:
    image: ${project}:test
  relay:
    image: ${project}:test
"@ | Set-Content -LiteralPath $override -Encoding utf8
if ($ShutdownMatrix) {
 $null = New-Item -ItemType Directory -Path $markers
 @'
    environment:
      PYTHONPATH: /app
      RELAY_CONCURRENCY: "1"
      RELAY_SHUTDOWN_CASE: ${RELAY_SHUTDOWN_CASE:-baseline}
      RELAY_SHUTDOWN_STAGE: ${RELAY_SHUTDOWN_STAGE:-none}
    command: ["python", "/tmp/relay_shutdown_probe.py"]
    volumes:
      - ./tests/relay_shutdown_probe.py:/tmp/relay_shutdown_probe.py:ro
'@ | Add-Content -LiteralPath $override -Encoding utf8
 $mount = '      - ./' + (Split-Path -Leaf $markers) + ':/relay-shutdown'
 Add-Content -LiteralPath $override -Value $mount -Encoding utf8
}
try {
 docker compose -f compose.yaml -f $override -p $project --profile relay-test config --quiet
 if ($LASTEXITCODE) { throw 'Compose config invalid' }
 docker compose -f compose.yaml -f $override -p $project build backend
 if ($LASTEXITCODE) { throw 'Compose image build failed' }
 docker compose -f compose.yaml -f $override -p $project --profile relay-test up -d --wait relay
 if ($LASTEXITCODE) { throw 'Compose startup failed' }
 docker compose -f compose.yaml -f $override -p $project exec -T relay python -c "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:9091/ready').read().decode()); print(urlopen('http://127.0.0.1:9091/metrics').read().decode())"
 if ($LASTEXITCODE) { throw 'Relay diagnostics failed' }
 docker compose -f compose.yaml -f $override -p $project exec -T redis sh -ec 'REDISCLI_AUTH="$COMPOSE_REDIS_PASSWORD" redis-cli SET relay:verify:retained fixture'
 if ($LASTEXITCODE) { throw 'Could not seed isolated Redis persistence fixture' }
 docker compose -f compose.yaml -f $override -p $project restart redis
 if ($LASTEXITCODE) { throw 'Could not restart isolated Redis' }
 docker compose -f compose.yaml -f $override -p $project --profile relay-test up -d --wait relay
 if ($LASTEXITCODE) { throw 'Relay did not become ready after Redis restart' }
 $retained = docker compose -f compose.yaml -f $override -p $project exec -T redis sh -ec 'REDISCLI_AUTH="$COMPOSE_REDIS_PASSWORD" redis-cli --raw GET relay:verify:retained'
 if ($LASTEXITCODE -ne 0 -or $retained -ne 'fixture') { throw 'Redis persistence fixture lost' }
 Write-Output 'Isolated Redis restart retained the persistence fixture and Relay is ready.'
 docker compose -f compose.yaml -f $override -p $project ps -a
 docker compose -f compose.yaml -f $override -p $project logs --tail 8 migrate relay-role-bootstrap relay
 if ($ShutdownMatrix) {
  docker compose -f compose.yaml -f $override -p $project stop relay
  if ($LASTEXITCODE) { throw 'Could not stop baseline isolated relay' }
  & ./backend/.venv/Scripts/python.exe -u ./tests/verify_relay_shutdown.py $project $override $markers
  if ($LASTEXITCODE) { throw 'Relay shutdown matrix failed' }
 }
} finally {
 docker compose -f compose.yaml -f $override -p $project --profile relay-test down
 Remove-Item -LiteralPath $override
 if (Test-Path -LiteralPath $markers) {
  Get-ChildItem -LiteralPath $markers -File | ForEach-Object {
   Remove-Item -LiteralPath $_.FullName
  }
  Remove-Item -LiteralPath $markers
 }
}
