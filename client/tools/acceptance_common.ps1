# Помощники приёмки; собственные каталоги создаются защищёнными, существующие ACL не меняются.
function Test-Revision([string]$Repo, [string]$ExpectedHead) {
    Set-Location $Repo
    $actual = & git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual.Trim() -cne $ExpectedHead) { throw 'REVISION_MISMATCH' }
    $dirty = & git status --porcelain
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'REPOSITORY_NOT_CLEAN' }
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
