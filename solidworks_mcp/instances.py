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


class StopRefused(RuntimeError):
    """The instance was left running; the message says why."""


def _member(obj, name):
    """Value of a no-argument getter.

    On a late-bound SolidWorks connection these are properties, and calling the
    value raises a COM error; a plain bound method (a test double) is called.
    A COM object is callable too, so it is recognised by ``_oleobj_`` and kept.
    """
    value = getattr(obj, name)
    if callable(value) and not hasattr(value, '_oleobj_'):
        value = value()
    return value


def unsaved_titles(app) -> List[str]:
    """Titles of open documents with unsaved changes."""
    titles = []
    doc = _member(app, 'GetFirstDocument')
    while doc:
        try:
            if _member(doc, 'GetSaveFlag'):
                titles.append(str(_member(doc, 'GetTitle')))
        except Exception:
            # A document that cannot be inspected is treated as unsaved.
            titles.append('<unreadable document>')
        doc = _member(doc, 'GetNext')
    return titles


def terminate_process(pid: int) -> None:
    import win32con
    handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, pid)
    try:
        win32api.TerminateProcess(handle, 1)
    finally:
        handle.Close()


def _alive_as(pid: int, identity_of: Callable[[int], Optional[str]], started: str) -> bool:
    """True while ``pid`` is still the process created at ``started``."""
    try:
        return identity_of(pid) == started
    except RuntimeError:
        return False  # the PID now belongs to another application


def stop_instance(pid: int, session_file: Optional[Path], force: bool = False,
                  timeout: float = 120.0, poll: float = 1.0, *,
                  connect: Callable[[int], object],
                  identity: Optional[Callable[[int], Optional[str]]] = None,
                  terminate: Callable[[int], None] = terminate_process,
                  sleep: Callable[[float], None] = None,
                  clock: Callable[[], float] = None) -> dict:
    """Close this chat's SolidWorks, refusing while a document has unsaved changes.

    Only the PID recorded in ``session_file`` may be stopped. ``force`` discards
    unsaved changes and, if the instance does not exit in ``timeout`` seconds (or
    cannot be inspected), terminates it after re-checking its creation time.
    """
    import time
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    if identity is None:
        from .automation.managed_session import process_identity as identity
    recorded = session_pid(session_file)
    if recorded is None:
        raise StopRefused('A readable --session-file belonging to this chat is required')
    if recorded != pid:
        raise StopRefused(f'PID {pid} is not this chat\'s instance (session file records PID {recorded}); '
                          'another chat\'s SolidWorks is never closed')
    started = identity(pid)
    if started is None:
        return {'pid': pid, 'stopped': True, 'method': 'already_exited', 'discarded': []}

    discarded: List[str] = []
    app = None
    try:
        app = connect(pid)
        discarded = unsaved_titles(app)
    except Exception as exc:
        if not force:
            raise StopRefused(f'PID {pid} could not be inspected for unsaved documents ({exc}); '
                              'nothing was closed. Use --force to terminate it anyway')
    if discarded and not force:
        raise StopRefused(f'PID {pid} has unsaved changes in: {", ".join(discarded)}; '
                          'save them or use --force to discard them')

    exit_error = None
    if app is not None:
        try:
            app.ExitApp()
        except Exception as exc:  # the call may fail as the process goes away
            exit_error = str(exc)
        deadline = clock() + timeout
        while _alive_as(pid, identity, started):
            if clock() >= deadline:
                break
            sleep(poll)
        else:
            result = {'pid': pid, 'stopped': True, 'method': 'exit', 'discarded': discarded}
            if exit_error:
                result['exit_call_error'] = exit_error
            return result

    if not _alive_as(pid, identity, started):
        return {'pid': pid, 'stopped': True, 'method': 'exit', 'discarded': discarded}
    if not force:
        raise StopRefused(f'PID {pid} did not exit within {timeout:g} s; it was left running. '
                          'Use --force to terminate it')
    terminate(pid)
    return {'pid': pid, 'stopped': True, 'method': 'terminated', 'discarded': discarded}
