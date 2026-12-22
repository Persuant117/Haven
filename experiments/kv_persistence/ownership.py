"""Haven: lightweight Windows process-ownership test, no models or private data.
Uses the installed llama-swap and embedded Python, leaves Haven files untouched.
The ownership primitive is reusable by the eventual Bonsai lifecycle wrapper.
"""
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(r'C:\HavenExample\Haven-v2\build')
SWAP = Path(r'C:\HavenExample\Haven\llama-swap\llama-swap.exe')
WORK = Path(r'C:\HavenExample\ComfyUI_windows_portable')
SELF = Path(__file__).resolve()


class BasicLimits(C.Structure):
    _fields_ = [('PerProcessUserTimeLimit', C.c_int64),
                ('PerJobUserTimeLimit', C.c_int64), ('LimitFlags', W.DWORD),
                ('MinimumWorkingSetSize', C.c_size_t), ('MaximumWorkingSetSize', C.c_size_t),
                ('ActiveProcessLimit', W.DWORD), ('Affinity', C.c_size_t),
                ('PriorityClass', W.DWORD), ('SchedulingClass', W.DWORD)]


class IOCounters(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in ('ReadOperationCount','WriteOperationCount',
        'OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]


class ExtendedLimits(C.Structure):
    _fields_ = [('BasicLimitInformation', BasicLimits), ('IoInfo', IOCounters),
                ('ProcessMemoryLimit', C.c_size_t), ('JobMemoryLimit', C.c_size_t),
                ('PeakProcessMemoryUsed', C.c_size_t), ('PeakJobMemoryUsed', C.c_size_t)]


def kernel():
    k = C.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateJobObjectW': ([C.c_void_p, W.LPCWSTR], W.HANDLE),
        'SetInformationJobObject': ([W.HANDLE, C.c_int, C.c_void_p, W.DWORD], W.BOOL),
        'AssignProcessToJobObject': ([W.HANDLE, W.HANDLE], W.BOOL),
        'GetCurrentProcess': ([], W.HANDLE),
        'OpenProcess': ([W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        'WaitForSingleObject': ([W.HANDLE, W.DWORD], W.DWORD),
        'TerminateProcess': ([W.HANDLE, W.UINT], W.BOOL),
        'CloseHandle': ([W.HANDLE], W.BOOL),
        'QueryFullProcessImageNameW': ([W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)], W.BOOL),
    }
    for name, (args, result) in signatures.items():
        f = getattr(k, name)
        f.argtypes, f.restype = args, result
    return k


def own_process_tree():
    """Join an unnamed, non-inheritable kill-on-close job BEFORE spawning.
    Keep its sole handle open until this wrapper exits. Do not close it early:
    the wrapper itself is a member. A failure prevents child launch.
    """
    k = kernel()
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise C.WinError(C.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if not k.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)):
        error = C.get_last_error()
        k.CloseHandle(job)
        raise C.WinError(error)
    if not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
        error = C.get_last_error()
        k.CloseHandle(job)
        raise C.WinError(error)
    return job  # raw handle; intentionally not closed by Python


def watch_gateway():
    """Hold the actual parent process handle, not a recurring PID lookup."""
    k = kernel()
    pid = os.getppid()
    h = k.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not h:
        raise C.WinError(C.get_last_error())
    try:
        buf = C.create_unicode_buffer(32768)
        n = W.DWORD(len(buf))
        if not k.QueryFullProcessImageNameW(h, 0, buf, C.byref(n)):
            raise C.WinError(C.get_last_error())
        if os.path.normcase(os.path.abspath(buf.value)) != os.path.normcase(os.path.abspath(SWAP)):
            raise RuntimeError('Wrapper parent is not the expected llama-swap executable: ' + buf.value)
        if k.WaitForSingleObject(h, 0) != 258:  # WAIT_TIMEOUT = parent alive
            raise RuntimeError('Gateway already exited')
    except BaseException:
        k.CloseHandle(h)
        raise
    def monitor():
        # A dead gateway or unexpected wait error must not leave its child alive.
        k.WaitForSingleObject(h, 0xffffffff)
        os._exit(0)  # OS closes the job handle, killing any remaining descendants
    threading.Thread(target=monitor, daemon=True).start()
    return pid


