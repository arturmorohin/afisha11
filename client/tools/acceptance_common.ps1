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
