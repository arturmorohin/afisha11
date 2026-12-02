# Все функции применяются только к новому расходному каталогу и существующему venv.
function Test-Revision([string]$Repo, [string]$ExpectedHead) {
    Set-Location $Repo
    $actual = & git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual.Trim() -cne $ExpectedHead) { throw 'REVISION_MISMATCH' }
    $dirty = & git status --porcelain
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'REPOSITORY_NOT_CLEAN' }
}
function Test-PrivateAcl([string]$Path) {
    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    $current = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($owner -ne $current) { throw 'ACL_OWNER_NOT_CURRENT_USER' }
    $trusted = @($current, 'S-1-5-18', 'S-1-5-32-544') # user, SYSTEM, Administrators
    $write = [long]([System.Security.AccessControl.FileSystemRights]::WriteData) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::AppendData) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::WriteAttributes) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::WriteExtendedAttributes) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::Delete) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::ChangePermissions) -bor
             [long]([System.Security.AccessControl.FileSystemRights]::TakeOwnership) -bor 0x50000000
    $rules = $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { continue }
        if (($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0) { continue }
        if (([long]$rule.FileSystemRights -band $write) -ne 0 -and $rule.IdentityReference.Value -notin $trusted) {
            throw 'ACL_UNTRUSTED_WRITE_ACCESS'
        }
    }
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
