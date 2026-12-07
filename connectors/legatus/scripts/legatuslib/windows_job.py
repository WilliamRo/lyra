"""Release a newly created Windows child only after the host assigns its Job Object."""
import ctypes
from ctypes import wintypes

CREATE_SUSPENDED = 0x00000004
TH32CS_SNAPTHREAD = 0x00000004
THREAD_SUSPEND_RESUME = 0x0002


class ThreadEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
                ("thread_id", wintypes.DWORD), ("process_id", wintypes.DWORD),
                ("base_priority", wintypes.LONG), ("delta_priority", wintypes.LONG),
                ("flags", wintypes.DWORD)]


def resume_primary_thread(pid):
    # Popen closes the primary thread handle. A newly created suspended process
    # has a single thread; keep its process handle alive while looking it up.
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Thread32First.argtypes = api.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    api.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenThread.restype = wintypes.HANDLE
    api.GetProcessIdOfThread.argtypes = [wintypes.HANDLE]
    api.GetProcessIdOfThread.restype = wintypes.DWORD
    api.ResumeThread.argtypes = [wintypes.HANDLE]
    api.ResumeThread.restype = wintypes.DWORD
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = api.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ThreadEntry()
        entry.size = ctypes.sizeof(entry)
        more = api.Thread32First(snapshot, ctypes.byref(entry))
        while more and entry.process_id != pid:
            more = api.Thread32Next(snapshot, ctypes.byref(entry))
        if not more:
            raise ctypes.WinError(ctypes.get_last_error())
        # QUERY_LIMITED_INFORMATION permits verifying ownership on the handle.
        thread = api.OpenThread(THREAD_SUSPEND_RESUME | 0x0800, False, entry.thread_id)
        if not thread:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if api.GetProcessIdOfThread(thread) != pid or api.ResumeThread(thread) != 1:
                raise OSError("could not resume the assigned provider thread")
        finally:
            api.CloseHandle(thread)
    finally:
        api.CloseHandle(snapshot)
