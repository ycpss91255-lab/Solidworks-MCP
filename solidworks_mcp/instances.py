"""Find the SolidWorks processes on this machine and which of them can be pinned.

One agent should drive one SolidWorks (``SOLIDWORKS_TARGET_PID``). A process can
only be pinned when it is registered in the Running Object Table (ROT) of the
caller's Windows session; a process started in another session (SSH, a service)
is invisible there. Nothing in this module calls into SolidWorks beyond reading
the ROT, so it is safe to run against any instance.
"""
import ctypes
import json
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Set

import pythoncom
import win32api
import win32process

ROT_PREFIX = "SolidWorks_PID_"


def running_pids() -> List[int]:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                      ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    found = []
    for pid in win32process.EnumProcesses():
        try:
            handle = win32api.OpenProcess(0x1000, False, pid)
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(buffer))
                if query(int(handle), 0, buffer, ctypes.byref(length)):
                    if Path(buffer.value).name.casefold() == 'sldworks.exe':
                        found.append(pid)
            finally:
                handle.Close()
        except win32api.error:
            continue
    return found


def windows_session_id(pid: int) -> Optional[int]:
    """Windows session of ``pid``, or None when it cannot be read."""
    session = wintypes.DWORD()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    if kernel.ProcessIdToSessionId(wintypes.DWORD(pid), ctypes.byref(session)):
        return int(session.value)
    return None


def own_windows_session() -> Optional[int]:
    return windows_session_id(win32api.GetCurrentProcessId())


def rot_pids() -> Set[int]:
    """PIDs of SolidWorks registered in this Windows session's ROT."""
    pythoncom.CoInitialize()
    try:
        rot = pythoncom.GetRunningObjectTable()
        context = pythoncom.CreateBindCtx(0)
        found = set()
        for moniker in rot.EnumRunning():
            name = moniker.GetDisplayName(context, None)
            if name.startswith(ROT_PREFIX) and name[len(ROT_PREFIX):].isdigit():
                found.add(int(name[len(ROT_PREFIX):]))
        return found
    finally:
        pythoncom.CoUninitialize()


def session_pid(session_file: Optional[Path]) -> Optional[int]:
    """PID recorded in this chat's session file, or None."""
    if not session_file:
        return None
    try:
        state = json.loads(Path(session_file).read_text(encoding='utf-8'))
        return int(state['pid'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def list_instances(session_file: Optional[Path] = None,
                   pids: Optional[Callable[[], Iterable[int]]] = None,
                   session_of: Optional[Callable[[int], Optional[int]]] = None,
                   own_session: Optional[Callable[[], Optional[int]]] = None,
                   rot: Optional[Callable[[], Set[int]]] = None,
                   identity: Optional[Callable[[int], Optional[str]]] = None) -> List[dict]:
    """One entry per SLDWORKS.exe: pid, started, windows_session, pinnable, this_chat.

    ``pinnable`` means registered in the ROT of the caller's own Windows
    session; a process in another session is never pinnable from here.
    """
    if identity is None:
        from .automation.managed_session import process_identity as identity
    pids = pids or running_pids
    session_of = session_of or windows_session_id
    own_session = own_session or own_windows_session
    registered = (rot or rot_pids)()
    mine = session_pid(session_file)
    here = own_session()
    entries = []
    for pid in sorted(pids()):
        try:
            started = identity(pid)
        except Exception:
            started = None
        session = session_of(pid)
        entries.append({
            'pid': pid,
            'started': started,
            'windows_session': session,
            'pinnable': pid in registered and (session is None or here is None or session == here),
            'this_chat': mine is not None and pid == mine,
        })
    return entries
