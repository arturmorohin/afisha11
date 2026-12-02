param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedHead,
    [Parameter(Mandatory=$true)][string]$VenvPython,
    [Parameter(Mandatory=$true)][string]$LocalReport,
    [Parameter(Mandatory=$true)][string]$ReportPath,
    [Parameter(Mandatory=$true)][string]$SafeRoot,
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/serv/a11ui\.[A-Za-z0-9]{8}$')][string]$Base,
    [string]$Vm = 'serv@192.168.1.60'
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $PSScriptRoot 'acceptance_common.ps1')
if ($Vm -cne 'serv@192.168.1.60') { throw 'UNEXPECTED_VM' }
if ($Base -ceq '/home/serv/a11ui.t9yHbmXz') { throw 'OLD_SERVER_BASE_REJECTED' }
Assert-NotElevated
$baseLocal = [IO.Path]::GetFullPath($SafeRoot).TrimEnd('\')
$profile = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')
if ([IO.Path]::GetDirectoryName($baseLocal) -ine $profile -or [IO.Path]::GetFileName($baseLocal) -cnotmatch '^afisha11-run-[0-9a-f]{32}$') { throw 'SAFEROOT_INVALID' }
$reportDir = [IO.Path]::GetFullPath((Split-Path -Parent $ReportPath))
if ([IO.Path]::GetDirectoryName($reportDir) -ine $baseLocal -or [IO.Path]::GetFileName($reportDir) -cnotmatch '^afisha11-gui-report-[0-9a-f]{32}$' -or
    [IO.Path]::GetFileName($ReportPath) -cne 'gui.json') { throw 'REPORT_PATH_MUST_BE_NEW_PRIVATE_SAFEROOT_DIRECTORY' }
New-ProtectedDirectory $reportDir
$work = Join-Path $baseLocal ('afisha11-gui-' + [guid]::NewGuid().ToString('N'))
New-ProtectedDirectory $work
$report = [ordered]@{ kind='gui'; expected_head=$ExpectedHead; server_head='NOT_RUN'; run_id='NOT_RUN'; test_url='NOT_RUN'; retained_work='NOT_RUN'; local_unit=$null; local_component_qt=$null; local_evidence_heads=$null; local_failed_groups=@(); local_all_checks_passed=$null; previous_report=$null; local_config_general=$null; local_config_positive=$null; local_config_ancestor_refusal=$null; settings_persistence='BLOCKED_OR_NOT_RUN'; settings_mode='NO_SAVE_EXPLICIT'; gui_path='NOT_RUN'; api='NOT_RUN'; manual_gui='NOT_RUN'; registration='NOT_RUN'; password_change='NOT_RUN'; totp='NOT_RUN'; screenshots='NOT_RUN'; system_keyring='NOT_RUN'; client_cleanup='NOT_RUN'; server_cleanup='NOT_RUN'; geometry_cleanup='NOT_RUN'; overall='INCOMPLETE'; failed_stage='NOT_RUN'; stop_reason='NOT_RUN' }
$utf8State=Set-AcceptanceUtf8
$stage='REVISION'; $ssh=$null; $url=$null; $namespace=$null; $serverSeen=$false; $vaultResult='NOT_RUN'; $oldAcl=$env:AFISHA_ACL_TEST_CONFIG
try {
    foreach ($tool in @('git','ssh','scp')) { if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "MISSING_$tool" } }
    Test-Revision $Repo $ExpectedHead
    $stage='LOCAL_REPORT'
    $item = Get-Item -LiteralPath $LocalReport -Force -ErrorAction Stop
    $local = Get-Content -Raw -Encoding UTF8 -LiteralPath $LocalReport | ConvertFrom-Json
    if ($local.kind -cne 'local' -or $local.head -cne $ExpectedHead -or $local.local_tests_completed -cne 'PASS' -or
        $local.local_cleanup -cne 'PASS' -or $local.component_qt.status -cne 'PASS' -or
        [IO.Path]::GetFullPath($local.python) -ine [IO.Path]::GetFullPath($VenvPython)) { throw 'LOCAL_REPORT_NOT_ACCEPTABLE' }
    $report.local_unit=$local.unit; $report.local_component_qt=$local.component_qt
    $report.local_evidence_heads=$local.evidence_heads; $report.local_failed_groups=@($local.failed_groups); $report.local_all_checks_passed=$local.all_checks_passed; $report.previous_report=$local.previous_report
    $report.local_config_general=$local.config_general; $report.local_config_positive=$local.config_positive; $report.local_config_ancestor_refusal=$local.config_ancestor_refusal
    if ($local.config_positive.status -eq 'PASS') { $report.settings_persistence='PASS' }
    elseif ($local.config_ancestor_refusal.status -eq 'PASS') { $report.settings_persistence='BLOCKED' }
    $stage='VENV'; Test-Venv $VenvPython $false
    $stage='QT_ENVIRONMENT'; Test-QtEnvironment
    $stage='SERVER_MANIFEST'
    $manifestPath=Join-Path $work 'manifest.json'
    & scp "${Vm}:$Base/manifest.json" $manifestPath
    if ($LASTEXITCODE -ne 0) { throw 'SCP_MANIFEST_FAILED' }
    $manifest=Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
    if ($manifest.head -cne $ExpectedHead -or $manifest.run_id -cnotmatch '^[a-f0-9]{32}$' -or
        $manifest.run_id -ceq 'cca545c9cbd8f3916b8c893e386ac12d' -or
        $manifest.public_cert -cne "$Base/run/ca-$($manifest.run_id).crt" -or
        $manifest.socket -cne "$Base/run/app.sock" -or $manifest.cert_sha256 -cnotmatch '^[a-f0-9]{64}$') { throw 'SERVER_MANIFEST_MISMATCH' }
    $report.server_head=$manifest.head; $namespace=$manifest.run_id; $report.run_id=$namespace; $serverSeen=$true
    $ca=Join-Path $work ("ca-$namespace.crt")
    & scp "${Vm}:$($manifest.public_cert)" $ca
    if ($LASTEXITCODE -ne 0) { throw 'SCP_PUBLIC_CA_FAILED' }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $ca).Hash.ToLowerInvariant() -cne $manifest.cert_sha256) { throw 'CERT_HASH_MISMATCH' }
    $stage='SSH_TUNNEL'
    $listener=[System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback,0)
    $listener.Start(); $port=$listener.LocalEndpoint.Port; $listener.Stop()
    $url="https://127.0.0.1:$port"; $report.test_url=$url
    $forward="127.0.0.1:${port}:$($manifest.socket)"
    $ssh=Start-Process -FilePath ssh -ArgumentList @('-N','-o','ExitOnForwardFailure=yes','-L',$forward,$Vm) -NoNewWindow -PassThru
    $stage='API'; $apiOk=$false
    for ($i=0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 1; $ssh.Refresh(); if ($ssh.HasExited) { break }
        & $VenvPython -m client.tools.acceptance_probe api --url $url --namespace $namespace --ca $ca
        if ($LASTEXITCODE -eq 0) { $apiOk=$true; break }
    }
    if (-not $apiOk) { $report.api='FAIL'; throw 'API_TLS_FAILED' }
    $report.api='PASS'
    & $VenvPython -m client.tools.acceptance_probe vault-available --url $url --namespace $namespace
    $hasVault=($LASTEXITCODE -eq 0)
    if (-not $hasVault) { Write-Host 'Keyring недоступен: только сеанс в памяти, после закрытия восстановление невозможно.' }
    $argsGui=@('-m','client','--server',$url,'--ca-bundle',$ca,'--no-save-settings','--vault-namespace',$namespace)
    $stage='MANUAL_GUI'
    Write-Host 'Первый запуск: каталог -> карточка -> ошибочный вход -> успешный вход. Закройте окно без выхода.'
    & $VenvPython @argsGui
    if ($LASTEXITCODE -ne 0) { throw 'GUI_FIRST_FAILED' }
    if ($hasVault) { Write-Host 'Второй запуск: проверьте восстановление, затем выйдите.' }
    else { Write-Host 'Второй запуск: проверьте отсутствие восстановления, войдите снова при необходимости.' }
    Write-Host 'Регистрация, смена пароля sofia и TOTP admin. Выйдите и закройте окно.'
    & $VenvPython @argsGui
    if ($LASTEXITCODE -ne 0) { throw 'GUI_SECOND_FAILED' }
    Write-Host 'Третий запуск: проверьте, что сеанс после выхода не восстановился; закройте окно.'
    & $VenvPython @argsGui
    if ($LASTEXITCODE -ne 0) { throw 'GUI_THIRD_FAILED' }
    $report.manual_gui=Answer 'Основной GUI-путь и видимое уведомление о несохранении адреса подтверждены?'
    $report.registration=Answer 'Ветвь регистрации выполнена?'
    $report.password_change=Answer 'Обязательная смена пароля выполнена?'
    $report.totp=Answer 'Настройка и повторный вход с TOTP выполнены?'
    $report.screenshots=Answer 'Безопасные снимки рабочего окна и среда/масштаб сохранены?'
    if ($hasVault) { $report.system_keyring=Answer 'Системный keyring: восстановление и удаление после выхода подтверждены?' }
    else { $report.system_keyring='NOT_RUN' }
} catch {
    $report.failed_stage=$stage; $report.stop_reason=$_.Exception.Message
    Write-Host "Остановка: $stage / $($report.stop_reason)"
} finally {
    $env:AFISHA_ACL_TEST_CONFIG=$oldAcl
    if ($url -and $namespace -and (Test-Path -LiteralPath $VenvPython)) {
        try {
            & $VenvPython -m client.tools.acceptance_probe vault-clean --url $url --namespace $namespace
            if ($LASTEXITCODE -eq 0) { $vaultResult='PASS' } elseif ($LASTEXITCODE -eq 2) { $vaultResult='NOT_RUN' } else { $vaultResult='FAIL' }
        } catch { $vaultResult='FAIL' }
    }
    if ($url -and $namespace) {
        try {
            & $VenvPython -m client.tools.acceptance_probe geometry-clean --url $url --namespace $namespace
            if ($LASTEXITCODE -eq 0) { $report.geometry_cleanup='PASS' } else { $report.geometry_cleanup='FAIL' }
        } catch { $report.geometry_cleanup='FAIL' }
    }
    $tunnelClean=$true
    if ($ssh) {
        try { $ssh.Refresh(); if (-not $ssh.HasExited) { Stop-Process -Id $ssh.Id -ErrorAction Stop; $ssh.WaitForExit(10000) | Out-Null; $ssh.Refresh(); if (-not $ssh.HasExited) { $tunnelClean=$false } } }
        catch { $tunnelClean=$false }
    }
    if ($serverSeen) {
        Write-Host 'Остановите новый расходный сервер Ctrl+C, дождитесь его REPORT и нажмите Enter.'
        Read-Host | Out-Null
        $serverReport=Join-Path $work 'server-report.txt'
        try {
            & scp "${Vm}:$Base/REPORT.txt" $serverReport
            if ($LASTEXITCODE -eq 0) {
                $lines=Get-Content -LiteralPath $serverReport
                if (($lines -contains "HEAD=$ExpectedHead") -and ($lines -contains "RUN_ID=$namespace") -and ($lines -contains 'STOP_AND_CLEANUP=PASS') -and ($lines -contains 'EXIT=0')) { $report.server_cleanup='PASS' }
                else { $report.server_cleanup='FAIL' }
            }
        } catch { $report.server_cleanup='NOT_RUN' }
    }
    $filesClean=$false
    if ($vaultResult -ne 'FAIL' -and $tunnelClean) {
        try { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction Stop; $filesClean=-not (Test-Path -LiteralPath $work) } catch { $filesClean=$false }
    }
    if (-not $filesClean) { $report.retained_work=$work }
    if ($vaultResult -ne 'FAIL' -and $tunnelClean -and $filesClean) { $report.client_cleanup='PASS' }
    elseif ($vaultResult -eq 'FAIL' -or -not $tunnelClean -or ($vaultResult -eq 'PASS' -and -not $filesClean)) { $report.client_cleanup='FAIL' }
    $required=@('api','manual_gui','registration','password_change','totp','screenshots','client_cleanup','server_cleanup','geometry_cleanup')
    if ($report.failed_stage -eq 'NOT_RUN' -and @($required | Where-Object { $report[$_] -ne 'PASS' }).Count -eq 0) { $report.gui_path='PASS' }
    elseif (@($required | Where-Object { $report[$_] -eq 'FAIL' }).Count -gt 0) { $report.gui_path='FAIL' }
    # GUI без сохранения не является приёмкой блока 1 и не доказывает сохранение или keyring.
    $report.overall='INCOMPLETE'
    try {
        $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $ReportPath -Encoding UTF8 -ErrorAction Stop
        Write-Host "GUI_REPORT=$ReportPath"; $report | Format-List
    } finally { Restore-AcceptanceUtf8 $utf8State }
}
if ($report.gui_path -ne 'PASS') { exit 1 }
