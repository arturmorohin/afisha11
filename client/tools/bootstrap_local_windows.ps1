param([Parameter(Mandatory=$true)][string]$ExpectedHead)
# ASCII-only verified bootstrap, executed from memory after SHA-256 verification.
$ErrorActionPreference = 'Stop'
$stage = 'ELEVATION'; $root = $null; $repo = $null; $python = $null; $reportPath = $null
$checks = [ordered]@{ elevation='NOT_RUN'; ancestor='NOT_RUN'; new_root='NOT_RUN'; clone='NOT_RUN'; base_python='NOT_RUN'; venv='NOT_RUN'; dependencies='NOT_RUN'; unit='NOT_RUN'; qt='NOT_RUN' }
$oldLocation=(Get-Location).Path
$oldPythonPath=$env:PYTHONPATH; $oldPythonHome=$env:PYTHONHOME; $oldNoUser=$env:PYTHONNOUSERSITE
$oldPipVars=@{}; Get-ChildItem Env: | Where-Object { $_.Name -like 'PIP_*' } | ForEach-Object { $oldPipVars[$_.Name]=$_.Value }
$oldCaVars=@{}; foreach ($n in @('SSL_CERT_FILE','SSL_CERT_DIR','REQUESTS_CA_BUNDLE','CURL_CA_BUNDLE')) { $oldCaVars[$n]=[Environment]::GetEnvironmentVariable($n,'Process') }
$oldGitGlobal=$env:GIT_CONFIG_GLOBAL; $oldGitSystem=$env:GIT_CONFIG_NOSYSTEM
function Show-Stop([string]$Why) {
    Write-Host 'BOOTSTRAP_STATUS=INCOMPLETE'
    Write-Host "FAILED_STAGE=$stage"
    Write-Host "REASON=$Why"
    Write-Host ('CHECKS=' + ($checks | ConvertTo-Json -Compress))
    if ($root) { Write-Host "SAFE_ROOT=$root" }
    if ($reportPath -and (Test-Path -LiteralPath $reportPath -PathType Leaf)) { Write-Host "LOCAL_REPORT=$reportPath" }
    else { Write-Host 'LOCAL_REPORT=NOT_CREATED; unit and Qt were not run unless CHECKS says otherwise.' }
}
# Windows native primitives: no changes to an existing directory or ACL.
try {
if (-not ('AfishaBootstrapNative' -as [type])) {
Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public static class AfishaBootstrapNative {
    [StructLayout(LayoutKind.Sequential)] struct SA { public int size; public IntPtr sd; public int inherit; }
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr p, int a, out IntPtr t);
    [DllImport("advapi32.dll", SetLastError=true)] static extern bool GetTokenInformation(IntPtr t, int c, out int v, int n, out int r);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string s, int rev, out IntPtr sd, IntPtr size);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool CreateDirectory(string p, ref SA a);
    [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr p);
    public static bool Elevated() {
        IntPtr t; int v, n;
        if (!OpenProcessToken(GetCurrentProcess(), 8, out t)) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { if (!GetTokenInformation(t, 20, out v, 4, out n)) throw new Win32Exception(Marshal.GetLastWin32Error());
            if (v != 0 && v != 1) throw new Exception("Invalid TokenElevation"); return v == 1;
        } finally { CloseHandle(t); }
    }
    public static void CreatePrivate(string path, string sid) {
        IntPtr sd; string s = "D:P(A;OICI;FA;;;" + sid + ")(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)";
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor(s, 1, out sd, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { SA a = new SA(); a.size = Marshal.SizeOf(typeof(SA)); a.sd = sd;
            if (!CreateDirectory(path, ref a)) throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally { LocalFree(sd); }
    }
}
'@
}
# Conservative capability checks, no effective-access calculation.
function Read-State([string]$Path, [bool]$ProtectedObject) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "REPARSE_POINT: $Path" }
    $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new((Get-Acl -LiteralPath $Path -ErrorAction Stop).GetSecurityDescriptorBinaryForm(), 0)
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($sid, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4')
    if ($null -eq $raw.Owner -or $raw.Owner.Value -notin @($sid,'S-1-5-18','S-1-5-32-544')) { throw "UNTRUSTED_OWNER: $Path" }
    if ($null -eq $raw.DiscretionaryAcl -or (([int]$raw.ControlFlags -band [int][System.Security.AccessControl.ControlFlags]::DiscretionaryAclPresent) -eq 0)) { throw "NULL_DACL: $Path" }
    $deleteSelf = $false; $createChild = $false
    foreach ($ace in $raw.DiscretionaryAcl) {
        if ($ace -isnot [System.Security.AccessControl.CommonAce] -or $ace.IsCallback) { throw "UNSUPPORTED_ACE: $Path" }
        if ($ace.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessDenied) { continue }
        if ($ace.AceQualifier -ne [System.Security.AccessControl.AceQualifier]::AccessAllowed) { throw "UNSUPPORTED_ACE: $Path" }
        $other = $ace.SecurityIdentifier.Value; $flags = [int]$ace.AceFlags
        if ($other -in $trusted) { continue }
        if (($flags -band 8) -and (-not $ProtectedObject -or $other -eq 'S-1-3-0' -or -not $item.PSIsContainer -or -not ($flags -band 3))) { continue }
        $mask = [long]$ace.AccessMask -band [long]4294967295
        if ($ProtectedObject) { $danger = [long]268435456 -bor 1073741824 -bor 2 -bor 4 -bor 16 -bor 64 -bor 256 -bor 65536 -bor 262144 -bor 524288 }
        else { $danger = [long]268435456 -bor 64 -bor 262144 -bor 524288 }
        if ($mask -band $danger) { throw "ACL_CONSERVATIVE_REJECT: $Path; SID=$other; MASK=$mask; FLAGS=$flags" }
        if ($mask -band ([long]268435456 -bor 65536)) { $deleteSelf = $true }
        if ($mask -band ([long]268435456 -bor 1073741824 -bor 4)) { $createChild = $true }
    }
    return [pscustomobject]@{ path=$Path; delete_self=$deleteSelf; create_child=$createChild }
}
function Check-Chain([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if ($item -isnot [IO.DirectoryInfo]) { throw "NOT_DIRECTORY: $Path" }
    $states = @()
    while ($item) { $states += Read-State $item.FullName $false; $item = $item.Parent }
    for ($i=0; $i -lt $states.Count-1; $i++) {
        if ($states[$i].delete_self -and $states[$i+1].create_child) { throw "ACL_RENAME_AND_CREATE: $($states[$i].path); parent=$($states[$i+1].path)" }
    }
}
    if ([AfishaBootstrapNative]::Elevated()) { throw 'Open a normal PowerShell without administrator elevation.' }
    $checks.elevation='PASS'
    $stage='PROFILE_ANCESTORS'; $profile=[IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')
    Check-Chain $profile; $checks.ancestor='PASS'
    $stage='NEW_ROOT'; $root=Join-Path $profile ('afisha11-run-' + [guid]::NewGuid().ToString('N'))
    $sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    [AfishaBootstrapNative]::CreatePrivate($root,$sid)
    Read-State $root $true | Out-Null; $checks.new_root='PASS'
    $stage='CLONE'; $repo=Join-Path $root 'repo'; $hooks=Join-Path $root 'no-hooks'
    New-Item -ItemType Directory -Path $hooks -ErrorAction Stop | Out-Null
    $env:GIT_CONFIG_GLOBAL='NUL'; $env:GIT_CONFIG_NOSYSTEM='1'
    $ErrorActionPreference='Continue'
    & git -c "core.hooksPath=$hooks" clone --single-branch --branch arena/c1766e5a-afisha11 'git@github.com:arturmorohin/afisha11.git' $repo
    $code=$LASTEXITCODE; $ErrorActionPreference='Stop'
    if ($code -ne 0) { throw "GIT_CLONE_EXIT_$code" }
    $actual=& git -C $repo rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -cne $ExpectedHead) { throw 'CLONED_HEAD_MISMATCH' }
    $dirty=@(& git -C $repo status --porcelain)
    if ($LASTEXITCODE -ne 0 -or $dirty.Count -ne 0) { throw 'CLONE_NOT_CLEAN' }
    $checks.clone='PASS'
    $stage='BASE_PYTHON'; $launcher=Get-Command py.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1
    Check-Chain ([IO.Path]::GetDirectoryName($launcher.Source)); Read-State $launcher.Source $true | Out-Null
    $ErrorActionPreference='Continue'; $versions=@(& $launcher.Source '-0p' 2>&1); $code=$LASTEXITCODE; $ErrorActionPreference='Stop'
    if ($code -ne 0) { throw "PY_LAUNCHER_LIST_EXIT_$code" }
    $bases=@()
    foreach ($line in $versions) {
        if ("$line" -match '^\s*(?:-V:3\.13(?:-64)?|-3\.13(?:-64)?)\s+\*?\s*(.+python\.exe)\s*$') { $bases += $Matches[1].Trim() }
    }
    if ($bases.Count -eq 0) { throw 'CPYTHON_313_INSTALLATION_MISSING' }
    $basePython=$null; $baseErrors=@()
    foreach ($candidate in $bases) {
        try {
            $candidate=[IO.Path]::GetFullPath($candidate); $baseDir=[IO.Path]::GetDirectoryName($candidate)
            if ($candidate -ilike '*\afisha11-check-*\venv\*') { throw 'REJECTED_OLD_VENV' }
            Check-Chain $baseDir; Read-State $baseDir $true | Out-Null; Read-State $candidate $true | Out-Null
            foreach ($part in @('Lib','DLLs')) { $p=Join-Path $baseDir $part; if (Test-Path -LiteralPath $p) { Read-State $p $true | Out-Null } }
            $basePython=$candidate; break
        } catch { $baseErrors += $_.Exception.Message }
    }
    if (-not $basePython) { throw ('BASE_PYTHON_ACL_CONSERVATIVE_REJECT: ' + ($baseErrors -join ' | ')) }
    $checks.base_python='PASS'
    $env:PYTHONPATH=$null; $env:PYTHONHOME=$null; $env:PYTHONNOUSERSITE='1'
    foreach ($n in @($oldPipVars.Keys)) { [Environment]::SetEnvironmentVariable($n,$null,'Process') }
    foreach ($n in @($oldCaVars.Keys)) { [Environment]::SetEnvironmentVariable($n,$null,'Process') }
    $env:PIP_CONFIG_FILE='NUL'; $env:PIP_NO_CACHE_DIR='1'
    $stage='CREATE_VENV'; $venv=Join-Path $root 'venv'; $ErrorActionPreference='Continue'
    & $basePython -I -m venv $venv; $code=$LASTEXITCODE; $ErrorActionPreference='Stop'
    if ($code -ne 0) { throw "VENV_CREATE_EXIT_$code" }
    $python=Join-Path $venv 'Scripts\python.exe'; if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'VENV_PYTHON_MISSING' }
    Read-State $venv $true | Out-Null; $checks.venv='PASS'
    $stage='DEPENDENCIES'; Set-Location $repo; $ErrorActionPreference='Continue'
    & $python -I -m pip install --index-url https://pypi.org/simple --no-cache-dir --no-deps '--only-binary=:all:' -r 'client/requirements-windows-acceptance.txt'
    $code=$LASTEXITCODE; $ErrorActionPreference='Stop'
    if ($code -ne 0) { throw "PINNED_WHEELS_INSTALL_EXIT_$code" }
    $checks.dependencies='PASS'
    $stage='LOCAL_TESTS'; $checks.unit='UNKNOWN'; $checks.qt='UNKNOWN'; $reportDir=Join-Path $root ('afisha11-report-' + [guid]::NewGuid().ToString('N')); $reportPath=Join-Path $reportDir 'local.json'
    & (Join-Path $repo 'client\tools\acceptance_local_windows.ps1') -ExpectedHead $ExpectedHead -VenvPython $python -SafeRoot $root -ReportPath $reportPath
    $code=$LASTEXITCODE
    if (Test-Path -LiteralPath $reportPath -PathType Leaf) {
        $report=Get-Content -Raw -Encoding UTF8 -LiteralPath $reportPath | ConvertFrom-Json
        if ($report.unit) { $checks.unit=$report.unit.status } else { $checks.unit='NOT_RUN' }
        if ($report.component_qt) { $checks.qt=$report.component_qt.status } else { $checks.qt='NOT_RUN' }
    }
    if ($code -ne 0) { throw "LOCAL_TESTS_EXIT_$code" }
    Write-Host 'BOOTSTRAP_STATUS=PASS'; Write-Host "SAFE_ROOT=$root"; Write-Host "REPO=$repo"; Write-Host "VENV_PYTHON=$python"; Write-Host "LOCAL_REPORT=$reportPath"
} catch { Show-Stop $_.Exception.Message; throw }
finally {
    $env:PYTHONPATH=$oldPythonPath; $env:PYTHONHOME=$oldPythonHome; $env:PYTHONNOUSERSITE=$oldNoUser
    Get-ChildItem Env: | Where-Object { $_.Name -like 'PIP_*' } | ForEach-Object { [Environment]::SetEnvironmentVariable($_.Name,$null,'Process') }
    foreach ($n in @($oldPipVars.Keys)) { [Environment]::SetEnvironmentVariable($n,$oldPipVars[$n],'Process') }
    foreach ($n in @($oldCaVars.Keys)) { [Environment]::SetEnvironmentVariable($n,$oldCaVars[$n],'Process') }
    $env:GIT_CONFIG_GLOBAL=$oldGitGlobal; $env:GIT_CONFIG_NOSYSTEM=$oldGitSystem
    try { Set-Location -LiteralPath $oldLocation -ErrorAction Stop } catch { Write-Host 'LOCATION_RESTORE=FAIL' }
}
