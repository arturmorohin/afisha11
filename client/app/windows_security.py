"""Минимальные Win32 primitives для целостности конфигурации.

Проверки по именам не устраняют TOCTOU и не защищают от администратора,
SYSTEM или процессов того же пользователя. Не исправляют существующие ACL.
"""
import ctypes
from ctypes import wintypes
from pathlib import Path
from .windows_acl_policy import evaluate


def _api():
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    ptr = ctypes.c_void_p
    adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
                                          ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr),
                                          ctypes.POINTER(ptr), ctypes.POINTER(ptr)]
    adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
    adv.ConvertSidToStringSidW.argtypes = [ptr, ctypes.POINTER(ptr)]
    adv.ConvertSidToStringSidW.restype = wintypes.BOOL
    adv.GetAclInformation.argtypes = [ptr, ptr, wintypes.DWORD, ctypes.c_int]
    adv.GetAclInformation.restype = wintypes.BOOL
    adv.GetAce.argtypes = [ptr, wintypes.DWORD, ctypes.POINTER(ptr)]
    adv.GetAce.restype = wintypes.BOOL
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.OpenProcessToken.restype = wintypes.BOOL
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ptr, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.GetTokenInformation.restype = wintypes.BOOL
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ptr), ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ptr]; kernel.LocalFree.restype = ptr
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ptr]; kernel.CreateDirectoryW.restype = wintypes.BOOL
    return adv, kernel


def _sid_string(adv, kernel, sid):
    output = ctypes.c_void_p()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.wstring_at(output.value)
    finally:
        kernel.LocalFree(output)


def current_identity():
    adv, kernel = _api()
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        length = wintypes.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        if not length.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(length.value)
        if not adv.GetTokenInformation(token, 1, buf, length, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = _sid_string(adv, kernel, ctypes.c_void_p.from_buffer(buf).value)
        elevated = wintypes.DWORD()
        if not adv.GetTokenInformation(token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        if elevated.value not in (0, 1):
            raise OSError('Недопустимое значение TokenElevation')
        return sid, bool(elevated.value)
    finally:
        kernel.CloseHandle(token)


def current_sid():
    return current_identity()[0]


def snapshot(path, user=None, elevated=None):
    if user is None or elevated is None:
        user, elevated = current_identity()
    adv, kernel = _api()
    owner = ctypes.c_void_p(); dacl = ctypes.c_void_p(); sd = ctypes.c_void_p()
    rc = adv.GetNamedSecurityInfoW(str(path), 1, 5, ctypes.byref(owner), None,
                                   ctypes.byref(dacl), None, ctypes.byref(sd))
    if rc:
        raise ctypes.WinError(rc)
    try:
        entries = []
        if dacl.value:
            # ACL_SIZE_INFORMATION: AceCount, AclBytesInUse, AclBytesFree.
            info = (wintypes.DWORD * 3)()
            if not adv.GetAclInformation(dacl, info, ctypes.sizeof(info), 2):
                raise ctypes.WinError(ctypes.get_last_error())
            for i in range(info[0]):
                ace = ctypes.c_void_p()
                if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                header = (ctypes.c_ubyte * 4).from_address(ace.value)
                typ, flags = header[0], header[1]
                kind = {0: 'allow', 1: 'deny'}.get(typ, 'unsupported')
                mask = ctypes.c_uint32.from_address(ace.value + 4).value if kind != 'unsupported' else 0
                sid = _sid_string(adv, kernel, ace.value + 8) if kind != 'unsupported' else None
                entries.append({'sid': sid, 'access': kind, 'mask': mask,
                                'inherited': bool(flags & 16), 'inherit_only': bool(flags & 8),
                                'object_inherit': bool(flags & 1), 'container_inherit': bool(flags & 2)})
        return {'current_sid': user, 'owner_sid': _sid_string(adv, kernel, owner) if owner.value else None,
                'elevated': elevated, 'is_directory': Path(path).is_dir(),
                'dacl_present': bool(dacl.value), 'aces': entries}
    finally:
        kernel.LocalFree(sd)


def assert_safe(path):
    result = evaluate(snapshot(path))
    if not result['acceptable']:
        raise OSError('Небезопасные Windows ACL: ' + ', '.join(result['issues']))


def create_private_directory(path):
    """Создаёт только отсутствующий каталог с DACL в одном вызове CreateDirectoryW."""
    user = current_sid()
    adv, kernel = _api()
    sd = ctypes.c_void_p()
    # Только пользователь, SYSTEM и Administrators; ACE наследуются дочерними объектами.
    sddl = f'D:P(A;OICI;FA;;;{user})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [('nLength', wintypes.DWORD), ('lpSecurityDescriptor', ctypes.c_void_p),
                    ('bInheritHandle', wintypes.BOOL)]
    try:
        attrs = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attrs)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(sd)
    assert_safe(path)


def assert_safe_ancestors(path):
    from .windows_acl_policy import evaluate_ancestor_chain
    user, elevated = current_identity()
    ancestors = list(Path(path).parents)
    snapshots = []
    for ancestor in ancestors:
        info = ancestor.lstat()
        if getattr(info, 'st_file_attributes', 0) & 0x400:
            raise OSError('Перенаправление в пути настроек')
        snapshots.append(snapshot(ancestor, user, elevated))
    issues = evaluate_ancestor_chain(snapshots)
    if issues:
        index, reason = issues[0]
        raise OSError(f'ACL предка не прошла консервативную проверку: {ancestors[index]}: {reason}')
