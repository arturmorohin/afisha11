<#
Расходный серверный стенд Windows. Реальная Windows и изолированная от внешней сети ВМ обязательны.
Не использует установленный сервис PostgreSQL, не изменяет существующий кластер/репозиторий.
Данный комплект не испытан в Windows агентом; результат нельзя считать PASS заранее.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Repo,
    [Parameter(Mandatory=$true)][string]$ExpectedHead,
    [Parameter(Mandatory=$true)][string]$PgBin,
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$WorkRoot,
    [Parameter(Mandatory=$true)][string]$Locale,
    [Parameter(Mandatory=$true)][switch]$IsolatedVm
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$PSNativeCommandUseErrorActionPreference = $false
if (-not $IsWindows) { throw 'Нужна настоящая Windows и PowerShell 7' }
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Запускайте обычным непривилегированным пользователем' }
if (-not $IsolatedVm) { throw 'Нужна заранее изолированная Windows VM (без маршрута к реальным данным и внешним API)' }
if ($ExpectedHead -cnotmatch '^[0-9a-f]{40}$') { throw 'Нужен точный полный SHA-1 HEAD' }
$Repo = (Resolve-Path -LiteralPath $Repo).Path
$PgBin = (Resolve-Path -LiteralPath $PgBin).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
$WorkRoot = (Resolve-Path -LiteralPath $WorkRoot).Path
if (-not (Test-Path -LiteralPath $WorkRoot -PathType Container)) { throw 'WorkRoot должен быть защищённым каталогом' }
foreach ($name in @('initdb.exe','pg_ctl.exe','postgres.exe','psql.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $PgBin $name) -PathType Leaf)) { throw "Нет $name" }
}
$top = (& git -C $Repo rev-parse --show-toplevel); if ($LASTEXITCODE -ne 0) { throw 'Не найден Git репозиторий' }
$sha = (& git -C $Repo rev-parse HEAD); if ($LASTEXITCODE -ne 0 -or $sha -cne $ExpectedHead) { throw 'Неверный HEAD' }
$status = (& git -C $Repo status --porcelain); if ($LASTEXITCODE -ne 0 -or $status) { throw 'Нужна чистая копия' }
$Work = Join-Path $WorkRoot ('afisha11-win-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Work -ErrorAction Stop | Out-Null
$Data = Join-Path $Work 'data'
$Report = Join-Path $Work 'REPORT.txt'
$logDir = Join-Path $Work 'logs'; New-Item -ItemType Directory -Path $logDir | Out-Null
$started = $false; $safeToRemove = $false; $failed = $false
$old = @{}; foreach ($key in @('PGHOST','PGPORT','PGUSER','PGDATABASE','PGCLIENTENCODING','AFISHA_TEST_DSN','AFISHA_DB_DSN')) { $old[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }
function Mark([string]$name, [string]$value) { Add-Content -LiteralPath $Report -Value "$name=$value" -Encoding UTF8 }
function Run([string]$name, [string]$exe, [string[]]$arguments) {
    $log = Join-Path $logDir ($name + '.log')
    & $exe @arguments *> $log
    $code = $LASTEXITCODE
    if ($code -ne 0) { Mark $name "FAIL CODE=$code"; throw "${name}: процесс завершился с кодом $code (см. защищённый журнал)" }
    Mark $name 'PASS CODE=0'
}
try {
    Mark 'HEAD' $ExpectedHead
    Mark 'OS' ([Environment]::OSVersion.VersionString)
    foreach ($phase in @('initdb','start','identity','roles','clean-sql','demo-seed','demo-up','demo-verify-after','guard-down','demo-down-after-clear','demo-reup','demo-reverify','demo-sql','privileges-clean','afisha_clean-pytest','afisha_demo-pytest','stop','cleanup_data')) { Mark $phase 'NOT RUN (до выполнения)' }
    Mark 'ISOLATION' 'USER-ATTESTED; не проверена сценарием'
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start(); $port = $listener.LocalEndpoint.Port; $listener.Stop()
    $env:PGCLIENTENCODING = 'UTF8'; $env:PGHOST = '127.0.0.1'; $env:PGPORT = [string]$port; $env:PGUSER = 'afisha_probe'; $env:PGDATABASE = 'postgres'
    $psql = Join-Path $PgBin 'psql.exe'; $pgctl = Join-Path $PgBin 'pg_ctl.exe'
    Run 'python_version' $Python @('--version')
    Run 'postgres_version' (Join-Path $PgBin 'postgres.exe') @('--version')
    Mark 'PYTHON' ((Get-Content -LiteralPath (Join-Path $logDir 'python_version.log') -Raw).Trim())
    Mark 'POSTGRES' ((Get-Content -LiteralPath (Join-Path $logDir 'postgres_version.log') -Raw).Trim())
    Run 'pip_check' $Python @('-m','pip','check')
    Run 'initdb' (Join-Path $PgBin 'initdb.exe') @('-D',$Data,'--username=afisha_probe','--auth=trust','--encoding=UTF8',('--locale=' + $Locale))
    $safeToRemove = $true
    $started = $true
    Run 'start' $pgctl @('-D',$Data,'-l',(Join-Path $logDir 'postgres.log'),'-o',("-h 127.0.0.1 -p $port"),'-w','start')
    $actual = (& $psql -X -A -t -v ON_ERROR_STOP=1 -c 'SHOW data_directory').Trim()
    if ($LASTEXITCODE -ne 0 -or [IO.Path]::GetFullPath($actual).TrimEnd('\') -ine [IO.Path]::GetFullPath($Data).TrimEnd('\')) { throw 'Путь работающего кластера не совпал с созданным' }
    Mark 'identity' 'PASS CODE=0'
    $roles = @'
CREATE ROLE afisha_owner LOGIN; CREATE ROLE afisha_app LOGIN; CREATE ROLE afisha_readonly LOGIN; CREATE ROLE afisha_backup LOGIN;
GRANT pg_read_all_data TO afisha_backup;
CREATE DATABASE afisha_clean OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8';
CREATE DATABASE afisha_demo OWNER afisha_owner TEMPLATE template0 ENCODING 'UTF8';
ALTER DATABASE afisha_clean SET search_path=afisha,public;
ALTER DATABASE afisha_demo SET search_path=afisha,public;
REVOKE ALL ON DATABASE afisha_clean,afisha_demo FROM PUBLIC;
GRANT CONNECT ON DATABASE afisha_clean,afisha_demo TO afisha_owner,afisha_app,afisha_readonly,afisha_backup;
'@
    $rolesFile = Join-Path $Work 'roles.sql'; [IO.File]::WriteAllText($rolesFile, $roles, [Text.UTF8Encoding]::new($false))
    Run 'roles' $psql @('-X','-v','ON_ERROR_STOP=1','-d','postgres','-f',$rolesFile)
    foreach ($database in @('afisha_clean','afisha_demo')) {
        Run "$database-extensions" $psql @('-X','-v','ON_ERROR_STOP=1','-d',$database,'-c','CREATE EXTENSION pgcrypto; CREATE EXTENSION pg_trgm; REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO afisha_owner,afisha_app,afisha_readonly,afisha_backup; GRANT CREATE ON SCHEMA public TO afisha_owner;')
        Run "$database-schema" $psql @('-X','-v','ON_ERROR_STOP=1','-d',$database,'-c','SET ROLE afisha_owner','-f',(Join-Path $Repo 'db\out\afisha11_schema_full.sql'))
        $localeResult = (& $psql -X -A -t -v ON_ERROR_STOP=1 -d $database -c "SELECT lower('ЁЖ')='ёж' AND upper('ёж')='ЁЖ' AND 'ЁЖ' ILIKE 'ёж'").Trim()
        if ($LASTEXITCODE -ne 0 -or $localeResult -ne 't') { throw "Локаль базы $database не проходит кириллическую проверку" }
        Mark "$database-locale" 'PASS CODE=0'
    }
    Run 'clean-sql' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_clean','-f',(Join-Path $Repo 'db\tests\clean_install_test.sql'))
    # V018→V019 с настоящими demo-данными и безопасным отказом отката.
    $env:AFISHA_DB_DSN = "postgresql://afisha_owner@127.0.0.1:$port/afisha_demo"
    $migrate = Join-Path $Repo 'db\tools\migrate.py'
    Run 'demo-verify-before' $Python @($migrate,'verify')
    Run 'demo-down-empty' $Python @($migrate,'down','--steps','1')
    Run 'demo-seed' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_demo','-f',(Join-Path $Repo 'db\out\seed_demo.sql'))
    $before = (& $psql -X -A -t -v ON_ERROR_STOP=1 -d afisha_demo -c "SELECT md5(string_agg(to_jsonb(e)::text,',' ORDER BY id)) FROM afisha.event e").Trim()
    if ($LASTEXITCODE -ne 0 -or -not $before) { throw 'Нет demo-событий для миграции' }
    Run 'demo-up' $Python @($migrate,'up')
    Run 'demo-verify-after' $Python @($migrate,'verify')
    $after = (& $psql -X -A -t -v ON_ERROR_STOP=1 -d afisha_demo -c "SELECT md5(string_agg((to_jsonb(e)-'source_fetched_at'-'source_stale')::text,',' ORDER BY id)) FROM afisha.event e").Trim()
    if ($LASTEXITCODE -ne 0 -or $before -cne $after) { throw 'Содержимое событий изменилось при V019' }
    Run 'synthetic-metadata' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_demo','-c',"UPDATE afisha.event SET source_fetched_at='2020-01-01T00:00:00Z',source_stale=true WHERE id=(SELECT min(id) FROM afisha.event WHERE api_source_id IS NOT NULL)")
    & $Python $migrate down --steps 1 *> (Join-Path $logDir 'guard-down.log')
    if ($LASTEXITCODE -eq 0) { throw 'Guard V019 не отклонил потерю метаданных' }
    $guard = (& $psql -X -A -t -v ON_ERROR_STOP=1 -d afisha_demo -c "SELECT count(*) FROM afisha.event WHERE source_stale AND source_fetched_at='2020-01-01T00:00:00Z'").Trim()
    if ($LASTEXITCODE -ne 0 -or $guard -ne '1') { throw 'Guard не сохранил synthetic метаданные' }
    Mark 'guard-down' 'PASS: отказ и данные сохранены'
    Run 'demo-verify-after-guard' $Python @($migrate,'verify')
    Run 'clear-synthetic-metadata' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_demo','-c',"UPDATE afisha.event SET source_fetched_at=NULL,source_stale=NULL WHERE source_fetched_at='2020-01-01T00:00:00Z' AND source_stale")
    Run 'demo-down-after-clear' $Python @($migrate,'down','--steps','1')
    $down = (& $psql -X -A -t -v ON_ERROR_STOP=1 -d afisha_demo -c "SELECT md5(string_agg(to_jsonb(e)::text,',' ORDER BY id)) FROM afisha.event e").Trim()
    if ($LASTEXITCODE -ne 0 -or $before -cne $down) { throw 'Содержимое событий изменилось при down' }
    Run 'demo-reup' $Python @($migrate,'up')
    Run 'demo-reverify' $Python @($migrate,'verify')
    Mark 'v019-data' 'PASS: содержимое событий и guard; владельцев/ACL проверить отдельно'
    Run 'demo-sql' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_demo','-f',(Join-Path $Repo 'db\tests\smoke_test.sql'))
    Run 'privileges-clean' $psql @('-X','-v','ON_ERROR_STOP=1','-d','afisha_clean','-f',(Join-Path $Repo 'db\tests\privileges_test.sql'))
    Push-Location (Join-Path $Repo 'server')
    try {
        foreach ($database in @('afisha_clean','afisha_demo')) {
            $env:AFISHA_TEST_DSN = "postgresql+psycopg://afisha_app@127.0.0.1:$port/$database"
            Run "$database-pytest" $Python @('-m','pytest','-q','-ra','tests')
            $summary = Get-Content -LiteralPath (Join-Path $logDir "$database-pytest.log") | Select-String -Pattern '\d+ passed|\d+ skipped|\d+ failed' | Select-Object -Last 1
            if ($summary) { Mark "$database-summary" ($summary.ToString().Trim()) } else { throw "Нет итоговой строки pytest $database" }
        }
    } finally { Pop-Location }
    Mark 'RESULT' 'TESTS FINISHED; skips и предупреждения требуют анализа; PT27 netns-зависимый тест на Windows пропускается'
    $safeToRemove = $true
} catch {
    $failed = $true; Mark 'RESULT' 'FAIL; смотрите защищённые журналы'; Mark 'ERROR_TYPE' ($_.Exception.GetType().Name)
} finally {
    if ($started) {
        & (Join-Path $PgBin 'pg_ctl.exe') -D $Data status *> (Join-Path $logDir 'stop-status.log')
        if ($LASTEXITCODE -eq 0) {
            & (Join-Path $PgBin 'pg_ctl.exe') -D $Data -m fast -w stop *> (Join-Path $logDir 'stop.log')
            if ($LASTEXITCODE -eq 0) { Mark 'stop' 'PASS CODE=0' } else { Mark 'stop' "FAIL CODE=$LASTEXITCODE"; $failed = $true; $safeToRemove = $false }
        } elseif (Test-Path -LiteralPath (Join-Path $Data 'postmaster.pid')) {
            Mark 'stop' 'FAIL: остался postmaster.pid, требуется ручная проверка'; $failed = $true; $safeToRemove = $false
        } else { Mark 'stop' 'NOT RUN: кластер не запущен' }
    }
    foreach ($key in $old.Keys) { [Environment]::SetEnvironmentVariable($key, $old[$key], 'Process') }
    if ($safeToRemove -and (Test-Path -LiteralPath $Data)) {
        try { Remove-Item -LiteralPath $Data -Recurse -Force; Mark 'cleanup_data' 'PASS' }
        catch { Mark 'cleanup_data' 'FAIL'; $failed = $true }
    }
    else { Mark 'cleanup_data' 'NOT RUN; при ошибке стенд сохранён для диагностики' }
    Mark 'REPORT' $Report
}
Write-Host "Отчёт (не передавать сырые журналы): $Report"
if ($failed) { exit 1 } else { exit 0 }
