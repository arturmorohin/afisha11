param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$ExpectedHead,
    [Parameter(Mandatory=$true)][string]$VenvPython,
    [Parameter(Mandatory=$true)][string]$SafeRoot,
    [Parameter(Mandatory=$true)][string]$PreviousLocalReport,
    [Parameter(Mandatory=$true)][string]$ReportPath
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $PSScriptRoot 'acceptance_common.ps1')
Assert-NotElevated
$base = [IO.Path]::GetFullPath($SafeRoot).TrimEnd('\')
$profile = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')
if ([IO.Path]::GetDirectoryName($base) -ine $profile -or [IO.Path]::GetFileName($base) -cnotmatch '^afisha11-run-[0-9a-f]{32}$') { throw 'SAFEROOT_INVALID' }
$previous = [IO.Path]::GetFullPath($PreviousLocalReport)
$previousDir = [IO.Path]::GetDirectoryName($previous)
if ([IO.Path]::GetDirectoryName($previousDir) -ine $base -or [IO.Path]::GetFileName($previousDir) -cnotmatch '^afisha11-report-[0-9a-f]{32}$' -or [IO.Path]::GetFileName($previous) -cne 'local.json') { throw 'PREVIOUS_REPORT_INVALID' }
$reportDir = [IO.Path]::GetFullPath((Split-Path -Parent $ReportPath))
if ([IO.Path]::GetDirectoryName($reportDir) -ine $base -or [IO.Path]::GetFileName($reportDir) -cnotmatch '^afisha11-report-[0-9a-f]{32}$' -or [IO.Path]::GetFileName($ReportPath) -cne 'local.json' -or $reportDir -ieq $previousDir) { throw 'NEW_REPORT_PATH_REQUIRED' }
$old = Get-Content -Raw -Encoding UTF8 -LiteralPath $previous | ConvertFrom-Json
$oldHead = 'c9db191ae42b51eb3f2133536ea0a0f49201663c'
if ($old.kind -cne 'local' -or $old.head -cne $oldHead -or $old.local_tests_completed -cne 'PASS' -or $old.local_cleanup -cne 'PASS' -or [IO.Path]::GetFullPath($old.python) -ine [IO.Path]::GetFullPath($VenvPython)) { throw 'PREVIOUS_REPORT_NOT_ACCEPTABLE' }
$oldHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $previous).Hash.ToLowerInvariant()
New-ProtectedDirectory $reportDir
$work = Join-Path $base ('afisha11-qt-resume-' + [guid]::NewGuid().ToString('N'))
$workCreated = $false
$report = [ordered]@{ kind='local'; head=$ExpectedHead; python=$VenvPython; unit=$old.unit; config_general=$old.config_general; config_positive=$old.config_positive; config_ancestor_refusal=$old.config_ancestor_refusal; component_qt=$null; symlink_capability=$old.symlink_capability; previous_report=$previous; previous_report_sha256=$oldHash; previous_head=$oldHead; evidence_heads=[ordered]@{unit=$oldHead; config_general=$oldHead; config_positive=$oldHead; config_ancestor_refusal=$oldHead; component_qt=$ExpectedHead}; local_tests_completed='NOT_RUN'; local_cleanup='NOT_RUN'; all_checks_passed=$false; failed_groups=@(); overall='INCOMPLETE'; failed_stage='NOT_RUN'; stop_reason='NOT_RUN' }
$utf8State=Set-AcceptanceUtf8
$oldAuto=$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD; $oldOpts=$env:PYTEST_ADDOPTS; $oldCounts=$env:AFISHA_TEST_COUNTS_PATH; $oldQtApi=$env:PYTEST_QT_API
$stage='REVISION'
try {
    Test-Revision $Repo $ExpectedHead
    $stage='VENV'; Test-Venv $VenvPython $false
    $stage='WORK_DIRECTORY'; New-ProtectedDirectory $work; $workCreated=$true
    $stage='COMPONENT_QT'; Test-QtEnvironment
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'; $env:PYTEST_ADDOPTS=''; $env:PYTEST_QT_API='pyside6'
    $report.component_qt = Run-Test 'component' @('client/tests/test_window.py') $true
    $report.local_tests_completed='PASS'
} catch {
    $report.failed_stage=$stage; $report.stop_reason=$_.Exception.Message
    Write-Host "Остановка: $stage / $($report.stop_reason)"
} finally {
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD=$oldAuto; $env:PYTEST_ADDOPTS=$oldOpts; $env:AFISHA_TEST_COUNTS_PATH=$oldCounts; $env:PYTEST_QT_API=$oldQtApi
    try { if ($workCreated) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction Stop }; $report.local_cleanup='PASS' }
    catch { $report.local_cleanup='FAIL' }
    if ($report.local_cleanup -eq 'FAIL' -and $report.failed_stage -eq 'NOT_RUN') { $report.failed_stage='CLEANUP'; $report.stop_reason='LOCAL_CLEANUP_FAILED' }
    $report.failed_groups=@(Get-AcceptanceNonPassGroups $report)
    $report.all_checks_passed=($report.local_tests_completed -eq 'PASS' -and $report.local_cleanup -eq 'PASS' -and $report.failed_groups.Count -eq 0)
    if ($report.all_checks_passed) { $report.overall='PASS' }
    if ($report.local_tests_completed -eq 'PASS' -and $report.failed_groups.Count -gt 0 -and $report.failed_stage -eq 'NOT_RUN') { $report.failed_stage='GROUP_RESULTS'; $report.stop_reason='NON_PASS_GROUPS' }
    try {
        $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $ReportPath -Encoding UTF8 -ErrorAction Stop
        Write-Host "LOCAL_REPORT=$ReportPath"; $report | Format-List
    } finally { Restore-AcceptanceUtf8 $utf8State }
}
if ($report.local_tests_completed -ne 'PASS' -or $report.local_cleanup -ne 'PASS' -or $report.component_qt.status -ne 'PASS') { exit 1 }
