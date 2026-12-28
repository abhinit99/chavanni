"""Assert actual OS file privacy, not the read-only attribute Windows reports as mode."""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_INHERITED_ACE = 0x10


def is_private(path: Path) -> bool:
    """Whether only this Windows account (and SYSTEM and Administrators) can use `path`."""
    import win32con

    from chavanni.core import windows_files

    with windows_files._open(path, win32con.READ_CONTROL) as handle:
        return windows_files._private(handle, repair=False)


def assert_private(path: Path) -> None:
    if os.name == "nt":
        assert is_private(path), path
    else:
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600), path


def loosen(path: Path) -> None:
    """Let other accounts read `path`: group/other bits on Unix, an Everyone ACE on Windows."""
    if os.name == "nt":
        import ntsecuritycon
        import win32security as security

        sd = security.GetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        acl.AddAccessAllowedAce(
            security.ACL_REVISION,
            ntsecuritycon.FILE_GENERIC_READ,
            security.CreateWellKnownSid(security.WinWorldSid),
        )
        sd.SetSecurityDescriptorDacl(True, acl, False)
        security.SetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION, sd)
    else:
        path.chmod(0o755 if path.is_dir() else 0o644)


@contextmanager
def _denied(path: Path, mask: int) -> Iterator[None]:
    """Deny the current account `mask` on `path` without touching its children, then restore it."""
    import win32api
    import win32con
    import win32security as security

    info = security.DACL_SECURITY_INFORMATION
    original = security.GetFileSecurity(str(path), info)
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = security.GetTokenInformation(token, security.TokenUser)[0]
    finally:
        token.Close()
    acl = security.ACL()
    acl.AddAccessDeniedAce(security.ACL_REVISION, mask, user)
    existing = original.GetSecurityDescriptorDacl()
    for i in range(existing.GetAceCount() if existing is not None else 0):
        (kind, flags), allowed, sid = existing.GetAce(i)
        assert kind == security.ACCESS_ALLOWED_ACE_TYPE, kind
        acl.AddAccessAllowedAceEx(security.ACL_REVISION, flags & ~_INHERITED_ACE, allowed, sid)
    modified = security.SECURITY_DESCRIPTOR()
    modified.SetSecurityDescriptorDacl(True, acl, False)
    modified.SetSecurityDescriptorControl(security.SE_DACL_PROTECTED, security.SE_DACL_PROTECTED)
    # SetFileSecurity does not propagate to the folder's existing children.
    security.SetFileSecurity(str(path), info | security.PROTECTED_DACL_SECURITY_INFORMATION, modified)
    try:
        yield
    finally:
        protection = (
            security.PROTECTED_DACL_SECURITY_INFORMATION
            if original.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
            else security.UNPROTECTED_DACL_SECURITY_INFORMATION
        )
        security.SetFileSecurity(str(path), info | protection, original)


@contextmanager
def unreadable_file(path: Path) -> Iterator[None]:
    """Like chmod 000: the file exists but its owner cannot read it."""
    if os.name == "nt":
        import ntsecuritycon

        with _denied(path, ntsecuritycon.FILE_GENERIC_READ):
            yield
    else:
        mode = stat.S_IMODE(path.stat().st_mode)
        path.chmod(0o000)
        try:
            yield
        finally:
            path.chmod(mode)


@contextmanager
def read_only_folder(path: Path) -> Iterator[None]:
    """Like chmod 0o500: existing entries stay usable but nothing can be added or removed."""
    if os.name == "nt":
        import ntsecuritycon

        mask = ntsecuritycon.FILE_ADD_FILE | ntsecuritycon.FILE_ADD_SUBDIRECTORY | ntsecuritycon.FILE_DELETE_CHILD
        with _denied(path, mask):
            yield
    else:
        mode = stat.S_IMODE(path.stat().st_mode)
        path.chmod(0o500)
        try:
            yield
        finally:
            path.chmod(mode)
