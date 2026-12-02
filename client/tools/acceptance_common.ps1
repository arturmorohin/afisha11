# Все функции применяются только к новому расходному каталогу и существующему venv.
function Test-Revision([string]$Repo, [string]$ExpectedHead) {
    Set-Location $Repo
    $actual = & git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual.Trim() -cne $ExpectedHead) { throw 'REVISION_MISMATCH' }
    $dirty = & git status --porcelain
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'REPOSITORY_NOT_CLEAN' }
}
# Read-only snapshot: SID, TokenElevation и DACL, без содержимого файла или имён аккаунтов.
function Get-PrivateAclResult([string]$Path, [string]$Python) {
    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    $bytes = $acl.GetSecurityDescriptorBinaryForm()
    $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new($bytes, 0)
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $elevation = & $Python -m client.tools.windows_token_elevation
    if ($LASTEXITCODE -ne 0 -or $elevation -notin @('0','1')) { throw 'ACL_ELEVATION_QUERY_FAILED' }
    $present = (([int]$raw.ControlFlags -band [int][System.Security.AccessControl.ControlFlags]::DiscretionaryAclPresent) -ne 0) -and ($null -ne $raw.DiscretionaryAcl)
    $aces = @()
    if ($present) {
        foreach ($item in $raw.DiscretionaryAcl) {
            $flags = [int]$item.AceFlags
            $kind = 'unsupported'; $sid = $null; $mask = 0
            if ($item -is [System.Security.AccessControl.CommonAce] -and -not $item.IsCallback) {
                $sid = $item.SecurityIdentifier.Value
                $mask = [long]$item.AccessMask -band [long]4294967295
                if ($item.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessAllowed) { $kind = 'allow' }
                elseif ($item.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessDenied) { $kind = 'deny' }
            }
            $aces += [pscustomobject]@{ sid=$sid; access=$kind; mask=$mask; inherited=[bool]($flags -band 16); inherit_only=[bool]($flags -band 8); object_inherit=[bool]($flags -band 1); container_inherit=[bool]($flags -band 2); ace_type=$item.AceType.ToString() }
        }
    }
    $ownerSid = if ($null -eq $raw.Owner) { $null } else { $raw.Owner.Value }
    $snapshot = [ordered]@{ current_sid=$identity.User.Value; owner_sid=$ownerSid; elevated=($elevation -eq '1');
        is_directory=[IO.Directory]::Exists($Path); dacl_present=[bool]$present; aces=@($aces) }
    $name = [guid]::NewGuid().ToString('N')
    $source = Join-Path $work ("acl-$name.json"); $result = Join-Path $work ("acl-$name-result.json")
    $snapshot | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $source -Encoding UTF8 -ErrorAction Stop
    & $Python -m client.tools.acl_policy $source $result | Out-Host
    $policyExit = $LASTEXITCODE
    if (-not (Test-Path -LiteralPath $result)) { throw 'ACL_POLICY_RESULT_UNAVAILABLE' }
    $parsed = Get-Content -Raw -Encoding UTF8 -LiteralPath $result | ConvertFrom-Json
    if ($policyExit -notin @(0,1) -or (($policyExit -eq 0) -ne [bool]$parsed.acceptable)) { throw 'ACL_POLICY_FAILED' }
    return $parsed
}
function Assert-PrivateAcl([string]$Path, [string]$Python, [string]$Label, [System.Collections.IDictionary]$Report) {
    $result = Get-PrivateAclResult $Path $Python
    $Report['acl_diagnostics'] = @($Report['acl_diagnostics']) + @([pscustomobject]@{ object=$Label; descriptor=$result })
    if (-not $result.acceptable) { throw ('ACL_POLICY_REJECTED_' + ($result.issues -join '_')) }
}
function Test-QtEnvironment {
    if ($env:QT_QPA_PLATFORM -and $env:QT_QPA_PLATFORM -notmatch '^windows(?::.*)?$') { throw 'QT_PLATFORM_NOT_NATIVE_WINDOWS' }
    if ($env:QT_PLUGIN_PATH -or $env:QT_QPA_PLATFORM_PLUGIN_PATH) { throw 'QT_EXTERNAL_PLUGIN_PATH_SET' }
}
function Test-Venv([string]$Python, [bool]$AllowTzdataInstall) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'VENV_MISSING_USE_EXPLICIT_FALLBACK' }
    & $Python -m client.tools.venv_guard
    $guardCode = $LASTEXITCODE
    if ($guardCode -eq 10 -and $AllowTzdataInstall) {
        & $Python -m pip install --index-url https://pypi.org/simple --no-deps '--only-binary=:all:' 'tzdata==2025.2'
        if ($LASTEXITCODE -ne 0) { throw 'TZDATA_INSTALL_FAILED' }
        & $Python -m client.tools.venv_guard
        $guardCode = $LASTEXITCODE
    }
    if ($guardCode -ne 0) { throw "VENV_INCOMPATIBLE_$guardCode" }
    & $Python -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'PIP_CHECK_FAILED' }
}
function Answer([string]$Question) {
    $answer = (Read-Host "$Question [PASS/FAIL/NOT_RUN]").Trim().ToUpperInvariant()
    if ($answer -in @('PASS','FAIL','NOT_RUN')) { return $answer }
    return 'NOT_RUN'
}

# CreateDirectoryW с заданным security descriptor создаёт каталог сразу с
# защищённой DACL; существующие объекты никогда не изменяются.
function Initialize-WindowsPrimitives {
    if ('AfishaAcceptanceNative' -as [type]) { return }
    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public static class AfishaAcceptanceNative {
    [StructLayout(LayoutKind.Sequential)] struct SA { public int size; public IntPtr descriptor; public int inherit; }
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr p, int a, out IntPtr t);
    [DllImport("advapi32.dll", SetLastError=true)] static extern bool GetTokenInformation(IntPtr t, int c, out int v, int n, out int r);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string s, int revision, out IntPtr sd, IntPtr size);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] static extern bool CreateDirectory(string name, ref SA attr);
    [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr p);
    public static bool Elevated() {
        IntPtr token; int value, size;
        if (!OpenProcessToken(GetCurrentProcess(), 8, out token)) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { if (!GetTokenInformation(token, 20, out value, 4, out size)) throw new Win32Exception(Marshal.GetLastWin32Error());
            if (value != 0 && value != 1) throw new Exception("Invalid TokenElevation"); return value == 1;
        } finally { CloseHandle(token); }
    }
    public static void CreatePrivate(string path, string sid) {
        IntPtr sd;
        string sddl = "D:P(A;OICI;FA;;;" + sid + ")(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)";
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, 1, out sd, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { SA a = new SA(); a.size = Marshal.SizeOf(typeof(SA)); a.descriptor = sd;
            if (!CreateDirectory(path, ref a)) throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally { LocalFree(sd); }
    }
}
'@
}
function Assert-NotElevated {
    Initialize-WindowsPrimitives
    if ([AfishaAcceptanceNative]::Elevated()) { throw 'ELEVATED: откройте обычный PowerShell без запуска от администратора; автоматического повышения нет' }
}
function New-ProtectedDirectory([string]$Path) {
    Initialize-WindowsPrimitives
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    [AfishaAcceptanceNative]::CreatePrivate($Path, $sid)
}

# Консервативная оценка: deny/effective access и членство в группах не рассчитываются.
# Права на один объект не равны правам на его детей.
function Get-AncestorAclState([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "ANCESTOR_REPARSE_POINT: $Path" }
    $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new((Get-Acl -LiteralPath $Path -ErrorAction Stop).GetSecurityDescriptorBinaryForm(), 0)
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($user, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4')
    if ($null -eq $raw.Owner -or $raw.Owner.Value -notin @($user, 'S-1-5-18', 'S-1-5-32-544')) { throw "ANCESTOR_UNTRUSTED_OWNER: $Path" }
    if (($null -eq $raw.DiscretionaryAcl) -or (([int]$raw.ControlFlags -band [int][System.Security.AccessControl.ControlFlags]::DiscretionaryAclPresent) -eq 0)) { throw "ANCESTOR_NULL_DACL: $Path" }
    $deleteSelf = $false; $createChild = $false
    foreach ($ace in $raw.DiscretionaryAcl) {
        if ($ace -isnot [System.Security.AccessControl.CommonAce] -or $ace.IsCallback) { throw "ANCESTOR_UNSUPPORTED_ACE: $Path" }
        if ($ace.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessDenied) { continue }
        if ($ace.AceQualifier -ne [System.Security.AccessControl.AceQualifier]::AccessAllowed) { throw "ANCESTOR_UNSUPPORTED_ACE: $Path" }
        $sid = $ace.SecurityIdentifier.Value; $flags = [int]$ace.AceFlags
        if ($sid -in $trusted -or ($flags -band 8)) { continue }
        $mask = [long]$ace.AccessMask -band [long]4294967295
        if ($mask -band ([long]268435456 -bor 64 -bor 262144 -bor 524288)) { throw "ANCESTOR_DELETE_CHILD_OR_CONTROL: $Path; SID=$sid; MASK=$mask; FLAGS=$flags" }
        if ($mask -band ([long]268435456 -bor 65536)) { $deleteSelf = $true }
        if ($mask -band ([long]268435456 -bor 1073741824 -bor 4)) { $createChild = $true }
    }
    return [pscustomobject]@{path=$Path; delete_self=$deleteSelf; create_child=$createChild}
}
function Assert-SafeAncestorChain([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if ($item -isnot [IO.DirectoryInfo]) { throw "ANCESTOR_NOT_DIRECTORY: $Path" }
    $states = @()
    while ($item) { $states += Get-AncestorAclState $item.FullName; $item = $item.Parent }
    for ($i=0; $i -lt $states.Count-1; $i++) {
        if ($states[$i].delete_self -and $states[$i+1].create_child) {
            throw "ANCESTOR_RENAME_AND_CREATE: $($states[$i].path); parent=$($states[$i+1].path)"
        }
    }
}
# Непосредственно защищаемые объекты: владельцы и DACL проверяются строже.
function Assert-VenvPathAcl([string]$Path, [bool]$Ancestor) {
    if ($Ancestor) { Assert-SafeAncestorChain $Path; return }
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "VENV_REPARSE_POINT: $Path" }
    $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new((Get-Acl -LiteralPath $Path -ErrorAction Stop).GetSecurityDescriptorBinaryForm(), 0)
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($user, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4')
    if ($null -eq $raw.Owner -or $raw.Owner.Value -notin @($user, 'S-1-5-18', 'S-1-5-32-544')) { throw "VENV_UNTRUSTED_OWNER: $Path" }
    if (($null -eq $raw.DiscretionaryAcl) -or (([int]$raw.ControlFlags -band [int][System.Security.AccessControl.ControlFlags]::DiscretionaryAclPresent) -eq 0)) { throw "VENV_NULL_DACL: $Path" }
    foreach ($ace in $raw.DiscretionaryAcl) {
        if ($ace -isnot [System.Security.AccessControl.CommonAce] -or $ace.IsCallback) { throw "VENV_UNSUPPORTED_ACE: $Path" }
        if ($ace.AceQualifier -eq [System.Security.AccessControl.AceQualifier]::AccessDenied) { continue }
        if ($ace.AceQualifier -ne [System.Security.AccessControl.AceQualifier]::AccessAllowed) { throw "VENV_UNSUPPORTED_ACE: $Path" }
        $sid = $ace.SecurityIdentifier.Value; $flags = [int]$ace.AceFlags
        if ($sid -in $trusted) { continue }
        if (($flags -band 8) -and ($sid -eq 'S-1-3-0' -or -not $item.PSIsContainer -or -not ($flags -band 3))) { continue }
        $mask = [long]$ace.AccessMask -band [long]4294967295
        $danger = [long]268435456 -bor 1073741824 -bor 2 -bor 4 -bor 16 -bor 64 -bor 256 -bor 65536 -bor 262144 -bor 524288
        if (($mask -band $danger) -ne 0) { throw "VENV_UNTRUSTED_WRITE_OR_CONTROL: $Path; SID=$sid; MASK=$mask; FLAGS=$flags" }
    }
}
function Assert-VenvIntegrityPermissions([string]$Python) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'VENV_MISSING_USE_EXPLICIT_FALLBACK' }
    $root = (Get-Item -LiteralPath $Python).Directory.Parent.FullName
    $rootParent = (Get-Item -LiteralPath $root).Parent.FullName
    Assert-SafeAncestorChain $rootParent
    Assert-VenvPathAcl $root $false
    Get-ChildItem -LiteralPath $root -Recurse -Force -ErrorAction Stop | ForEach-Object { Assert-VenvPathAcl $_.FullName $false }
}
