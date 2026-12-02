param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedHead,
    [Parameter(Mandatory=$true)][string]$VenvPython,
    [Parameter(Mandatory=$true)][string]$ReportPath,
    [Parameter(Mandatory=$true)][string]$SafeRoot
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $PSScriptRoot 'acceptance_common.ps1')
# Отказ до запуска Git/Python или записи данных при повышенном токене.
Assert-NotElevated
$base = [IO.Path]::GetFullPath($SafeRoot).TrimEnd('\')
$profile = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')
if ([IO.Path]::GetDirectoryName($base) -ine $profile -or [IO.Path]::GetFileName($base) -cnotmatch '^afisha11-run-[0-9a-f]{32}$') { throw 'SAFEROOT_INVALID' }
$reportDir = [IO.Path]::GetFullPath((Split-Path -Parent $ReportPath))
if ([IO.Path]::GetDirectoryName($reportDir) -ine $base -or [IO.Path]::GetFileName($reportDir) -cnotmatch '^afisha11-report-[0-9a-f]{32}$' -or
    [IO.Path]::GetFileName($ReportPath) -cne 'local.json') { throw 'REPORT_PATH_MUST_BE_NEW_PRIVATE_SAFEROOT_DIRECTORY' }
New-ProtectedDirectory $reportDir
$work = Join-Path $base ('afisha11-local-' + [guid]::NewGuid().ToString('N'))
$workCreated = $false
$report = [ordered]@{ kind='local'; head=$ExpectedHead; python=$VenvPython; unit=$null; component_qt=$null; config_general=$null; config_positive=$null; config_ancestor_refusal=$null; local_tests_completed='NOT_RUN'; symlink_capability='NOT_RUN'; local_cleanup='NOT_RUN'; overall='INCOMPLETE'; failed_stage='NOT_RUN'; stop_reason='NOT_RUN' }
$stage = 'REVISION'; $reason = 'NOT_RUN'
$oldAuto=$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD; $oldOpts=$env:PYTEST_ADDOPTS; $oldCounts=$env:AFISHA_TEST_COUNTS_PATH; $oldAcl=$env:AFISHA_ACL_TEST_CONFIG; $oldQtApi=$env:PYTEST_QT_API
function Run-Test([string]$Name, [string[]]$Tests, [bool]$Qt) {
    # PS 5.1 может превращать stderr native-процесса в PowerShell error.
    # Не прерывать чтение JUnit/counts; решение принимается по exit code.
    $ErrorActionPreference = 'Continue'
    $counts = Join-Path $work "$Name-counts.json"; $junit = Join-Path $work "$Name.xml"; $summary = Join-Path $work "$Name-summary.json"
    $env:AFISHA_TEST_COUNTS_PATH = $counts
    $argsTest = @('-m','pytest','-q','-ra','-p','client.tools.pytest_counts')
    if ($Qt) { $argsTest += @('-p','pytestqt.plugin') }
    $argsTest += @('--junitxml', $junit, '--basetemp', (Join-Path $work "pytest-$Name")) + $Tests
    & $VenvPython @argsTest | Out-Host
    $pytestExit = $LASTEXITCODE
    $result = [ordered]@{ status='INCOMPLETE'; collected=$null; passed=$null; failed=$null; errors=$null; skipped=$null; warnings=$null; exit_code=$pytestExit; failures=@(); skips=@(); unexpected_skips=@(); reason='RESULTS_UNAVAILABLE' }
    if (Test-Path -LiteralPath $counts) {
        $raw = Get-Content -Raw -Encoding UTF8 -LiteralPath $counts | ConvertFrom-Json
        foreach ($key in @('collected','passed','failed','errors','skipped','warnings')) { $result[$key] = $raw.$key }
    }
    if ((Test-Path -LiteralPath $counts) -and (Test-Path -LiteralPath $junit)) {
        & $VenvPython -m client.tools.junit_report $counts $junit $summary windows | Out-Host
        $analyzerExit = $LASTEXITCODE
        if (Test-Path -LiteralPath $summary) {
            $parsed = Get-Content -Raw -Encoding UTF8 -LiteralPath $summary | ConvertFrom-Json
            $result.failures = @($parsed.failures); $result.skips = @($parsed.skips); $result.unexpected_skips = @($parsed.unexpected_skips)
            $result.reason = if ($parsed.acceptable -and $pytestExit -eq 0 -and $analyzerExit -eq 0) { 'NONE' } elseif (@($parsed.unexpected_skips).Count -gt 0) { 'UNEXPECTED_SKIP' } else { 'PYTEST_FAILED_OR_INCOMPLETE' }
            if ($result.reason -eq 'NONE') { $result.status = 'PASS' }
            elseif ($pytestExit -ne 0) { $result.status = 'FAIL' }
        } else { $result.reason = 'JUNIT_SUMMARY_FAILED'; $result.unexpected_skips = @([pscustomobject]@{id='UNKNOWN'; reason='JUNIT_SUMMARY_FAILED'}) }
    }
    return [pscustomobject]$result
}
try {
    $stage = 'WORK_DIRECTORY'; New-ProtectedDirectory $work; $workCreated = $true
    $stage = 'REVISION'
    foreach ($tool in @('git')) { if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "MISSING_$tool" } }
    Test-Revision $Repo $ExpectedHead
    $stage = 'VENV'; Test-Venv $VenvPython $false
    # Диагностика без изменения Windows policies; сам тест symlink всё равно запускается.
    & $VenvPython -m client.tools.symlink_probe $work
    if ($LASTEXITCODE -eq 0) { $report.symlink_capability = 'AVAILABLE' }
    elseif ($LASTEXITCODE -eq 3) { $report.symlink_capability = 'UNAVAILABLE'; Write-Host 'Файловый symlink недоступен: Windows junction будет проверен отдельно; настройки ОС не менялись.' }
    else { $report.symlink_capability = 'ERROR' }
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'; $env:PYTEST_ADDOPTS = ''
    # Независимые группы выполняются все; ошибка ConfigStore не прерывает Qt.
    $stage = 'UNIT'
    $report.unit = Run-Test 'unit' @('client/tests/test_media.py','client/tests/test_api.py','client/tests/test_operations.py','client/tests/test_formatting_timezones.py','client/tests/test_acceptance_reporting.py','client/tests/test_acl_policy.py','client/tests/test_known_acl_scenarios.py','client/tests/test_launch_options.py','client/tests/test_windows_security.py::test_adapter_rejects_untrusted_and_accepts_safe','client/tests/test_windows_security.py::test_config_windows_path_fails_closed_on_acl_and_ancestor') $false
    $stage = 'CONFIG_GENERAL'
    $report.config_general = Run-Test 'config' @('client/tests/test_config.py::test_invalid_or_corrupt_settings_never_restore','client/tests/test_config.py::test_config_rejects_symlink','client/tests/test_config.py::test_insecure_permissions_do_not_restore','client/tests/test_config.py::test_reparse_attribute_rejected_without_following','client/tests/test_config.py::test_windows_config_rejects_junction') $false
    $stage = 'CONFIG_POSITIVE'
    # Оба исходных позитивных теста запускаются целиком и остаются FAIL при ошибке.
    $report.config_positive = Run-Test 'config-positive' @('client/tests/test_config.py::test_only_valid_server_url_is_saved','client/tests/test_windows_security.py::test_windows_config_private_creation_and_unsafe_existing_dacl') $false
    $stage = 'CONFIG_ANCESTOR_REFUSAL'
    $report.config_ancestor_refusal = Run-Test 'config-refusal' @('client/tests/test_windows_security.py::test_windows_config_known_ancestor_refusal') $false
    $stage = 'COMPONENT_QT'
    try {
        Test-QtEnvironment
        $env:PYTEST_QT_API = 'pyside6'
        $report.component_qt = Run-Test 'component' @('client/tests/test_window.py') $true
    } catch {
        $report.component_qt = [pscustomobject]@{status='INCOMPLETE'; reason='QT_ENVIRONMENT'; details=$_.Exception.Message}
    }
    $report.local_tests_completed = 'PASS'
    if ($report.unit.status -eq 'PASS' -and $report.config_general.status -eq 'PASS' -and
        $report.config_positive.status -eq 'PASS' -and $report.config_ancestor_refusal.status -eq 'PASS' -and $report.component_qt.status -eq 'PASS') { $report.overall = 'PASS' }
    $stage = 'COMPLETE'

} catch {
    $report.failed_stage = $stage
    $report.stop_reason = $_.Exception.Message
    $report.overall = 'INCOMPLETE'
    Write-Host "Остановка: $stage / $($report.stop_reason)"
} finally {
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD=$oldAuto; $env:PYTEST_ADDOPTS=$oldOpts; $env:AFISHA_TEST_COUNTS_PATH=$oldCounts
    $env:PYTEST_QT_API=$oldQtApi; $env:AFISHA_ACL_TEST_CONFIG=$oldAcl
    try { if ($workCreated) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction Stop }; $report.local_cleanup = 'PASS' }
    catch { $report.local_cleanup = 'FAIL'; $report.overall = 'INCOMPLETE' }
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $ReportPath -Encoding UTF8 -ErrorAction Stop
    Write-Host "LOCAL_REPORT=$ReportPath"
    $report | Format-List
}
if ($report.local_tests_completed -ne 'PASS' -or $report.local_cleanup -ne 'PASS') { exit 1 }
