"""A hard memory limit for the parser process, enforced by the operating system.

The application sets it from outside, before the process gets any source code. It never applies to
the application itself. Windows uses a job object and Linux ``RLIMIT_DATA``. See ADR 0017.
"""

import ctypes
import subprocess
import sys

BYTES_PER_MB = 1024 * 1024
DEFAULT_MEMORY_MB = 512

# The largest value whose bytes fit into the signed numbers of the operating system. This is no
# recommendation. A larger one could overflow and then mean something else, such as no limit.
MAX_MEMORY_MB = sys.maxsize // BYTES_PER_MB


class MemoryLimitError(Exception):
    """The limit could not be set, or the operating system does not confirm it."""


def memory_limit_bytes(megabytes: int) -> int:
    """Convert the setting to bytes. 512 gives 536,870,912.

    Raises:
        ValueError: The number is not positive or too large for the operating system.
    """
    if not 1 <= megabytes <= MAX_MEMORY_MB:
        raise ValueError(f"The memory limit must be from 1 to {MAX_MEMORY_MB} MB.")
    return megabytes * BYTES_PER_MB


if sys.platform == "win32":
    from ctypes import wintypes

    EXTENDED_LIMIT_INFORMATION = 9
    LIMIT_PROCESS_MEMORY = 0x100

    class BasicLimits(ctypes.Structure):
        """JOBOBJECT_BASIC_LIMIT_INFORMATION"""

        _fields_ = (
            ("per_process_user_time", ctypes.c_int64),
            ("per_job_user_time", ctypes.c_int64),
            ("limit_flags", wintypes.DWORD),
            ("minimum_working_set", ctypes.c_size_t),
            ("maximum_working_set", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        )

    class ExtendedLimits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION"""

        _fields_ = (
            ("basic", BasicLimits),
            ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    )  # fmt: skip
    kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
    )  # fmt: skip
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.IsProcessInJob.argtypes = (wintypes.HANDLE, wintypes.HANDLE, wintypes.LPBOOL)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    def limit_memory(process: subprocess.Popen[bytes], limit_bytes: int) -> None:
        """Limit the memory that a process can commit, and check that the limit is in place.

        If the application is in a job object itself, its limits stay, and the strictest one counts.

        Raises:
            MemoryLimitError: There is no confirmed limit. The caller must stop the process.
        """

        def check(succeeded: object) -> None:
            if not succeeded:
                raise ctypes.WinError(ctypes.get_last_error())

        handle = int(process._handle)  # type: ignore[attr-defined]
        size = ctypes.sizeof(ExtendedLimits)
        wanted, actual = ExtendedLimits(), ExtendedLimits()
        wanted.basic.limit_flags = LIMIT_PROCESS_MEMORY
        wanted.process_memory = limit_bytes
        is_inside = wintypes.BOOL()
        try:
            job = kernel32.CreateJobObjectW(None, None)
            check(job)
            try:
                check(
                    kernel32.SetInformationJobObject(
                        job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(wanted), size
                    )
                )
                check(kernel32.AssignProcessToJobObject(job, handle))
                check(
                    kernel32.QueryInformationJobObject(
                        job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(actual), size, None
                    )
                )
                check(kernel32.IsProcessInJob(handle, job, ctypes.byref(is_inside)))
            finally:
                # The job lives and stays in force until its process ends.
                kernel32.CloseHandle(job)
        except OSError as error:
            raise MemoryLimitError("Windows refused the memory limit.") from error
        if (
            not is_inside.value
            or not actual.basic.limit_flags & LIMIT_PROCESS_MEMORY
            or actual.process_memory != limit_bytes
        ):
            raise MemoryLimitError("Windows does not confirm the memory limit.")

else:

    def limit_memory(process: subprocess.Popen[bytes], limit_bytes: int) -> None:
        """Limit the private writable memory of a process, and check that the limit is in place.

        Both the soft and the hard limit are set, so the process cannot raise them again without a
        special right. A limit that is already stricter stays as it is.

        Raises:
            MemoryLimitError: There is no confirmed limit. The caller must stop the process.
        """

        def strictest(current: int) -> int:
            # "No limit" is -1 or a very large number, depending on the version of Python.
            return current if 0 <= current < limit_bytes else limit_bytes

        try:
            import resource

            kind = resource.RLIMIT_DATA
            soft, hard = resource.prlimit(process.pid, kind)
            wanted = (strictest(soft), strictest(hard))
            resource.prlimit(process.pid, kind, wanted)
            actual = resource.prlimit(process.pid, kind)
        except (ImportError, AttributeError) as error:
            raise MemoryLimitError("This system has no way to limit another process.") from error
        except (OSError, ValueError) as error:
            raise MemoryLimitError("The system refused the memory limit.") from error
        if actual != wanted:
            raise MemoryLimitError("The system does not confirm the memory limit.")
