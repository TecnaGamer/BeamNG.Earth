"""A test run's processes on Windows: a crash is the run's to report, not a dialog on the desktop, and no process
outlives the one that started it (#568).

    guard()             this process and every process it starts from then on: crashes silent (the error mode, which
                        children inherit, and Windows Error Reporting's no-UI flag, which is this process's own), and all
                        of them in a job object killed when this process ends, however it ends (a kill, a crash, cafe's
                        runner going down). Called by conftest.py (every pytest process), tools/run_tests.py,
                        drivability.py and solve_check.py. Nothing elsewhere: POSIX shows no dialog, and the runner kills
                        a module's process group there.
    crash_name(code)    the NTSTATUS a crashed process exited with, named ("access violation (0xc0000005)"), or 3 (the
                        C runtime's abort), else None

2026-12-14: test runs crashed natively (earthfast.pyd 0xc0000409, python313.dll 0xc0000005, the machine out of commit
memory) and each crash put a "Python has stopped working" dialog on the user's desktop. cafe's processes run with error
mode 0x8001, without SEM_NOGPFAULTERRORBOX. And 32 pool workers of a drivability run lived on after their parent died."""
import os

SEM_FAILCRITICALERRORS = 0x0001
SEM_NOGPFAULTERRORBOX = 0x0002
SEM_NOOPENFILEERRORBOX = 0x8000
WER_FAULT_REPORTING_NO_UI = 0x0020
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

CRASHES = {0xC0000005: "access violation", 0xC0000409: "fail fast (abort, stack buffer overrun)",
           0xC00000FD: "stack overflow", 0xC0000374: "heap corruption", 0xC0000602: "fail fast",
           0xC000001D: "illegal instruction", 0xC0000094: "integer divide by zero", 3: "abort"}

_job = None                     # the job's handle: kept open until the process ends, when its processes are killed


def crash_name(code):
    """The crash a process's exit code names on Windows (a system NTSTATUS error, 0xC0000000-0xCFFFFFFF: error severity,
    neither the customer nor the reserved bit, or 3, the C runtime's abort), else None (an exit, a POSIX signal's
    negative code)."""
    if code is None:
        return None
    c = int(code) & 0xFFFFFFFF
    if c != 3 and not 0xC0000000 <= c <= 0xCFFFFFFF:
        return None
    return "%s (%#010x)" % (CRASHES.get(c, "crash"), c)


def guard():
    """This process and the ones it starts: crashes silent, and none outliving it (the module's docstring). Raises
    OSError when Windows refuses the job (no run goes on with processes that could outlive it)."""
    global _job
    if os.name != "nt" or _job is not None:
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetErrorMode(k32.GetErrorMode() | SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX)
    k32.WerSetFlags(WER_FAULT_REPORTING_NO_UI)

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = Extended()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                       ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    _job = job
