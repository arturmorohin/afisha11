param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedHead,
    [Parameter(Mandatory=$true)][ValidatePattern('^serv@[A-Za-z0-9._-]+$')][string]$Vm,
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/serv/a11ui\.[A-Za-z0-9]{8}$')][string]$Base
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$work = Join-Path $env:TEMP ('afisha11-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work -ErrorAction Stop | Out-Null
$reportPath = Join-Path $env:TEMP ('afisha11-REPORT-' + [guid]::NewGuid().ToString('N') + '.json')
$report = [ordered]@{ expected_head=$ExpectedHead; server_head='NOT_RUN'; run_id='NOT_RUN'; test_url='NOT_RUN'; retained_work='NOT_RUN'; unit='NOT_RUN'; unit_count=0; api='NOT_RUN'; component_qt='NOT_RUN'; component_count=0; manual_gui='NOT_RUN'; registration='NOT_RUN'; password_change='NOT_RUN'; totp='NOT_RUN'; screenshots='NOT_RUN'; system_keyring='NOT_RUN'; client_cleanup='NOT_RUN'; server_cleanup='NOT_RUN'; overall='INCOMPLETE'; stage='START'; failed_stage='NOT_RUN' }
$ssh = $null; $py = $null; $url = $null; $namespace = $null; $serverSeen = $false; $vaultResult = 'NOT_RUN'
function Native-Check([string]$what) { if ($LASTEXITCODE -ne 0) { throw "$what exit=$LASTEXITCODE" } }
function Answer([string]$question) {
    $answer = (Read-Host "$question [PASS/FAIL/NOT_RUN]").Trim().ToUpperInvariant()
    if ($answer -in @('PASS','FAIL','NOT_RUN')) { return $answer }
    return 'NOT_RUN'
}
function Check-Junit([string]$path) {
    [xml]$xml = Get-Content -Raw -LiteralPath $path
    $suites = @($xml.SelectNodes('//testsuite'))
    if ($suites.Count -eq 0) { throw 'JUnit report has no suite' }
    $total = 0; $incomplete = 0
    foreach ($suite in $suites) {
        $total += [int]$suite.tests
        $incomplete += [int]$suite.failures + [int]$suite.errors + [int]$suite.skipped
    }
    if ($total -le 0 -or $incomplete -ne 0) { throw 'JUnit tests incomplete or skipped' }
    return $total
}
try {
    Set-Location $Repo
    $report.stage = 'REVISION'
    foreach ($tool in @('git','ssh','scp','py')) { if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Missing prerequisite: $tool" } }
    $actual = (& git rev-parse HEAD); Native-Check 'git rev-parse'
    if ($actual.Trim() -cne $ExpectedHead) { throw 'Client revision mismatch' }
    $dirty = (& git status --porcelain); Native-Check 'git status'
    if ($dirty) { throw 'Client clone is not clean' }
    $report.stage = 'SERVER_MANIFEST'
    $manifestPath = Join-Path $work 'manifest.json'
    & scp "${Vm}:$Base/manifest.json" $manifestPath
    Native-Check 'scp manifest'
    $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
    if ($manifest.head -cne $ExpectedHead -or $manifest.run_id -cnotmatch '^[a-f0-9]{32}$' -or
        $manifest.public_cert -cne "$Base/run/ca-$($manifest.run_id).crt" -or
        $manifest.socket -cne "$Base/run/app.sock" -or $manifest.cert_sha256 -cnotmatch '^[a-f0-9]{64}$') { throw 'Server manifest validation failed' }
    $report.server_head = $manifest.head; $namespace = $manifest.run_id; $report.run_id = $namespace; $serverSeen = $true
    $ca = Join-Path $work ("ca-$namespace.crt")
    & scp "${Vm}:$($manifest.public_cert)" $ca
    Native-Check 'scp public certificate'
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $ca).Hash.ToLowerInvariant() -cne $manifest.cert_sha256) { throw 'Public certificate hash mismatch' }
    $report.stage = 'PYTHON'
    & py -3 -c "import sys,platform; assert (3,11) <= sys.version_info[:2] <= (3,13) and platform.machine().lower() in ('amd64','x86_64'); print(sys.version.split()[0], platform.machine())"
    Native-Check 'Python version'
    & py -3 -m venv (Join-Path $work 'venv'); Native-Check 'venv'
    $py = Join-Path $work 'venv\Scripts\python.exe'
    & $py -m pip install --no-deps '--only-binary=:all:' -r client\requirements-windows-acceptance.txt; Native-Check 'pip install'
    & $py -m pip check; Native-Check 'pip check'
    $report.stage = 'UNIT'
    & $py -m pytest -q -ra --junitxml (Join-Path $work 'unit.xml') client\tests\test_api.py client\tests\test_config.py client\tests\test_operations.py
    if ($LASTEXITCODE -ne 0) { $report.unit = 'FAIL'; Native-Check 'unit pytest' }
    $report.unit_count = Check-Junit (Join-Path $work 'unit.xml'); $report.unit = 'PASS'
    $report.stage = 'COMPONENT_QT'
    & $py -m pytest -q -ra --junitxml (Join-Path $work 'qt.xml') client\tests\test_window.py
    if ($LASTEXITCODE -ne 0) { $report.component_qt = 'FAIL'; Native-Check 'Qt pytest' }
    $report.component_count = Check-Junit (Join-Path $work 'qt.xml'); $report.component_qt = 'PASS'
    $report.stage = 'SSH_TUNNEL'
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start(); $port = $listener.LocalEndpoint.Port; $listener.Stop()
    $url = "https://127.0.0.1:$port"; $report.test_url = $url
    $forward = "127.0.0.1:${port}:$($manifest.socket)"
    $ssh = Start-Process -FilePath ssh -ArgumentList @('-N','-o','ExitOnForwardFailure=yes','-L',$forward,$Vm) -NoNewWindow -PassThru
    $report.stage = 'API'
    $apiOk = $false
    for ($i=0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 1
        $ssh.Refresh(); if ($ssh.HasExited) { break }
        & $py -m client.tools.acceptance_probe api --url $url --namespace $namespace --ca $ca
        if ($LASTEXITCODE -eq 0) { $apiOk = $true; break }
    }
    if (-not $apiOk) { $report.api = 'FAIL'; throw 'API/TLS readiness failed' }
    $report.api = 'PASS'
    & $py -m client.tools.acceptance_probe vault-available --url $url --namespace $namespace
    $hasVault = ($LASTEXITCODE -eq 0)
    $config = Join-Path $work 'settings\client.json'
    $argsGui = @('-m','client','--server',$url,'--ca-bundle',$ca,'--config-file',$config,'--vault-namespace',$namespace)
    $report.stage = 'MANUAL_GUI'
    Write-Host 'Первый запуск: каталог -> карточка -> ошибочный вход -> успешный вход. Закройте окно без выхода.'
    & $py @argsGui; Native-Check 'GUI first run'
    Write-Host 'Второй запуск: проверьте восстановление сеанса, затем выйдите; выполните регистрацию, смену пароля sofia и TOTP admin. После проверок выйдите и закройте окно.'
    & $py @argsGui; Native-Check 'GUI second run'
    Write-Host 'Третий запуск: убедитесь, что после выхода сеанс не восстановился. Закройте окно.'
    & $py @argsGui; Native-Check 'GUI logout verification'
    $report.manual_gui = Answer 'Основной GUI-путь целиком выполнен?'
    $report.registration = Answer 'Ветвь регистрации выполнена?'
    $report.password_change = Answer 'Обязательная смена пароля выполнена?'
    $report.totp = Answer 'Настройка и повторный вход с TOTP выполнены?'
    $report.screenshots = Answer 'Безопасные снимки рабочего окна и среда/масштаб сохранены?'
    if ($hasVault) { $report.system_keyring = Answer 'Именно системный keyring: восстановление и удаление после выхода подтверждены?' }
    else { Write-Host 'Безопасный системный keyring недоступен: отметка NOT_RUN.' }
} catch {
    $report.failed_stage = $report.stage
    Write-Host ("Остановка на этапе " + $report.stage + ': ' + $_.Exception.Message)
} finally {
    if ($py -and $url -and $namespace -and (Test-Path -LiteralPath $py)) {
        & $py -m client.tools.acceptance_probe vault-clean --url $url --namespace $namespace
        if ($LASTEXITCODE -eq 0) { $vaultResult = 'PASS' } elseif ($LASTEXITCODE -eq 2) { $vaultResult = 'NOT_RUN' } else { $vaultResult = 'FAIL' }
    }
    $tunnelClean = $true
    if ($ssh) {
        try { $ssh.Refresh(); if (-not $ssh.HasExited) { Stop-Process -Id $ssh.Id -ErrorAction Stop; $ssh.WaitForExit(10000) | Out-Null; $ssh.Refresh(); if (-not $ssh.HasExited) { $tunnelClean = $false } } }
        catch { $tunnelClean = $false }
    }
    if ($serverSeen) {
        Write-Host 'Остановите расходный сервер Ctrl+C в его терминале, дождитесь REPORT и нажмите Enter.'
        Read-Host | Out-Null
        $serverReport = Join-Path $work 'server-report.txt'
        & scp "${Vm}:$Base/REPORT.txt" $serverReport
        if ($LASTEXITCODE -eq 0) {
            $lines = Get-Content -LiteralPath $serverReport
            if (($lines -contains "HEAD=$ExpectedHead") -and ($lines -contains "RUN_ID=$namespace") -and ($lines -contains 'STOP_AND_CLEANUP=PASS') -and ($lines -contains 'EXIT=0')) { $report.server_cleanup = 'PASS' }
            else { $report.server_cleanup = 'FAIL' }
        } else { $report.server_cleanup = 'NOT_RUN' }
    }
    $filesClean = $false
    if ($vaultResult -eq 'PASS' -and $tunnelClean) {
        try { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction Stop; $filesClean = -not (Test-Path -LiteralPath $work) }
        catch { $filesClean = $false }
    }
    if (-not $filesClean) { $report.retained_work = $work }
    if ($vaultResult -eq 'PASS' -and $tunnelClean -and $filesClean) { $report.client_cleanup = 'PASS' }
    elseif ($vaultResult -eq 'FAIL' -or -not $tunnelClean -or ($vaultResult -eq 'PASS' -and -not $filesClean)) { $report.client_cleanup = 'FAIL' }
    else { $report.client_cleanup = 'NOT_RUN' }
    $required = @('unit','api','component_qt','manual_gui','registration','password_change','totp','screenshots','system_keyring','client_cleanup','server_cleanup')
    if (@($required | Where-Object { $report[$_] -ne 'PASS' }).Count -eq 0) { $report.overall = 'PASS' }
    elseif (@($required | Where-Object { $report[$_] -eq 'FAIL' }).Count -gt 0) { $report.overall = 'FAIL' }
    $report.stage = 'DONE'
    $report | ConvertTo-Json | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Write-Host "Безопасный REPORT: $reportPath"
    $report | Format-List
}
if ($report.overall -ne 'PASS') { exit 1 }
