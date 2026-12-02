"""Windows-only CLI process containment."""

import asyncio
import ctypes
import subprocess
from ctypes import wintypes as w
from contextlib import contextmanager, suppress


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("per_process_time", ctypes.c_longlong), ("per_job_time", ctypes.c_longlong),
        ("flags", w.DWORD), ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t), ("active_process_limit", w.DWORD),
        ("affinity", ctypes.c_size_t), ("priority_class", w.DWORD), ("scheduling_class", w.DWORD),
    ]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", BasicLimits), ("io_counters", ctypes.c_ulonglong * 6),
        ("process_memory_limit", ctypes.c_size_t), ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class ThreadEntry(ctypes.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("tid", w.DWORD), ("pid", w.DWORD),
        ("base_priority", w.LONG), ("delta_priority", w.LONG), ("flags", w.DWORD),
    ]


kernel = ctypes.WinDLL("kernel32", use_last_error=True)


def _api(name, result, *args):
    function = getattr(kernel, name)
    function.argtypes, function.restype = args, result
    return function


create_job = _api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
set_job = _api("SetInformationJobObject", w.BOOL, w.HANDLE, w.INT, w.LPVOID, w.DWORD)
assign_job = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
close = _api("CloseHandle", w.BOOL, w.HANDLE)
snapshot_threads = _api("CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
first_thread = _api("Thread32First", w.BOOL, w.HANDLE, ctypes.POINTER(ThreadEntry))
next_thread = _api("Thread32Next", w.BOOL, w.HANDLE, ctypes.POINTER(ThreadEntry))
open_thread = _api("OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
resume_thread = _api("ResumeThread", w.DWORD, w.HANDLE)


@contextmanager
def kill_on_close_job(process_handle):
    job = create_job(None, None)
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # An empty job can nest under the process's inherited job on Windows 8+.
        attached = (job and set_job(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                    and assign_job(job, int(process_handle)))
        yield bool(attached)
    finally:
        if job:
            close(job)


def resume_suspended_process(pid):
    # Popen closes the primary thread handle. A suspended process has not run
    # user code yet, so its primary thread can be reopened from the snapshot.
    snapshot = snapshot_threads(0x00000004, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ThreadEntry(ctypes.sizeof(ThreadEntry))
        found = first_thread(snapshot, ctypes.byref(entry))
        while found:
            if entry.pid == pid:
                thread = open_thread(0x0002, False, entry.tid)  # THREAD_SUSPEND_RESUME
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if resume_thread(thread) == 0xFFFFFFFF:
                        raise ctypes.WinError(ctypes.get_last_error())
                    return
                finally:
                    close(thread)
            found = next_thread(snapshot, ctypes.byref(entry))
        raise OSError("Suspended CLI thread not found")
    finally:
        close(snapshot)


@contextmanager
def cli_job(transport, pid):
    process = transport.get_extra_info("subprocess")
    with kill_on_close_job(process._handle) as attached:
        resume_suspended_process(pid)
        yield attached


async def taskkill_tree(pid):
    with suppress(OSError, TimeoutError):
        async with asyncio.timeout(0.5):
            killer = await asyncio.create_subprocess_exec("taskkill", "/T", "/F", "/PID", str(pid),
                creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            await killer.wait()
