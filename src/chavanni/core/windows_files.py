"""Windows file privacy. Restrict the object itself, not unrelated existing children."""

from __future__ import annotations

import msvcrt
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import ntsecuritycon
import pywintypes
import win32api
import win32con
import win32file
import win32security as security

_INHERIT = win32con.CONTAINER_INHERIT_ACE | win32con.OBJECT_INHERIT_ACE
_SECURITY = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION


@contextmanager
def _open(path: Path, access: int) -> Iterator[pywintypes.HANDLE]:
    try:
        handle = win32file.CreateFile(
            str(path),
            access | ntsecuritycon.FILE_READ_ATTRIBUTES,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None,
            win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32file.FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        try:
            attributes = win32file.GetFileInformationByHandle(handle)[0]
            if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PermissionError(f"Not a regular file or directory: {path}")
            yield handle
        finally:
            handle.Close()
    except pywintypes.error as exc:
        raise OSError(None, exc.strerror, str(path), exc.winerror) from exc


def _private(handle: pywintypes.HANDLE, *, repair: bool) -> bool:
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = security.GetTokenInformation(token, security.TokenUser)[0]
    finally:
        token.Close()
    sd = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT, _SECURITY)
    if sd.GetSecurityDescriptorOwner() != user:
        raise PermissionError("Owned by another Windows account")
    acl = sd.GetSecurityDescriptorDacl()
    trusted = (
        user,
        security.CreateWellKnownSid(security.WinLocalSystemSid),
        security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid),
    )
    directory = win32file.GetFileInformationByHandle(handle)[0] & win32con.FILE_ATTRIBUTE_DIRECTORY
    inherits = False
    if acl is not None:
        for i in range(acl.GetAceCount()):
            ace = acl.GetAce(i)
            kind, flags = ace[0]
            if kind == security.ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != security.ACCESS_ALLOWED_ACE_TYPE or ace[-1] not in trusted:
                break
            if (
                ace[-1] == user
                and flags & _INHERIT == _INHERIT
                and not flags & win32con.NO_PROPAGATE_INHERIT_ACE
            ):
                inherits = True
        else:
            if not directory or inherits:
                return True
    if not repair:
        return False
    acl = security.ACL()
    acl.AddAccessAllowedAceEx(
        security.ACL_REVISION, _INHERIT if directory else 0, win32file.FILE_ALL_ACCESS, user
    )
    sd.SetSecurityDescriptorDacl(True, acl, False)
    sd.SetSecurityDescriptorControl(security.SE_DACL_PROTECTED, security.SE_DACL_PROTECTED)
    # SetSecurityInfo would also propagate to existing children of a user-specified folder.
    security.SetKernelObjectSecurity(handle, security.DACL_SECURITY_INFORMATION, sd)
    return _private(handle, repair=False)


def tighten(path: Path) -> None:
    with _open(path, win32con.READ_CONTROL | win32con.WRITE_DAC) as handle:
        if not _private(handle, repair=True):
            raise PermissionError(f"Windows could not make {path} private")


def is_private(path: Path) -> bool:
    with _open(path, win32con.READ_CONTROL) as handle:
        return _private(handle, repair=False)


def can_add_files(path: Path) -> bool:
    """Whether this account may create files in a folder. `os.access` ignores Windows ACLs."""
    try:
        win32file.CreateFile(
            str(path),
            ntsecuritycon.FILE_ADD_FILE,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None,
            win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_BACKUP_SEMANTICS,
            None,
        ).Close()
    except pywintypes.error:
        return False
    return True


def open_regular_file(path: Path, *, require_private: bool = False) -> int:
    """Return a binary read descriptor for the same object whose attributes were checked."""
    with _open(path, win32con.GENERIC_READ) as handle:
        if win32file.GetFileInformationByHandle(handle)[0] & win32con.FILE_ATTRIBUTE_DIRECTORY:
            raise IsADirectoryError(str(path))
        if require_private and not _private(handle, repair=False):
            raise PermissionError("Other Windows accounts can access this file")
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
        handle.Detach()  # Ownership passes to the CRT only after a successful conversion.
        return fd
