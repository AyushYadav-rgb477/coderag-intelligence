# ADR 0017: Memory limit of the parser process

- **Status:** Accepted
- **Date:** 2027-01-01

## Context

The limits for the file size and the time do not limit the memory of the parser
([ADR 0012](0012-isolated-source-parser.md)). One file of 1 MB needed more than 900 MB in less than 10
seconds. Issue 32 connects the parser to the ingestion, so this must be limited before.

## Decision

1. **The operating system enforces a hard limit** for every parser process. Windows uses a job object
   with a limit for each process, and Linux uses `RLIMIT_DATA`. This needs no new dependency.
2. **The application sets it from outside,** directly after it has started the process. It does not
   apply to the application. A process that replaces another gets it too.
3. **No source is sent without a confirmed limit.** The application sets the limit, reads it back and
   compares it. On Windows it also checks that the process is in the job. If a step fails, the process
   is stopped, its pipes and handles are closed, and the caller gets a `ParserProcessError`. This is an
   error of the system and not a failed file.
4. **Linux gets the soft and the hard limit.** Each is the lower one of ours and the existing one. So a
   stricter limit stays, and the process cannot raise its limit without a special right.
5. **The setting is `CODERAG_PARSER_MEMORY_MB`, 512 by default.** One MB is 1,048,576 bytes, as in the
   other settings, so 512 is exactly 536,870,912 bytes. The owner approved this number.
6. **Impossible values are rejected:** zero, negative numbers, fractions, and numbers whose bytes do not
   fit into a signed number of the system. -1 would mean no limit on Linux. The highest value follows
   from the system, 8,796,093,022,207 MB with 64 bits, and is no recommendation.
7. **A file that reaches the limit fails with `parser_crashed`.** There is no own code for it, see
   [below](#a-crash-at-the-limit).
8. **The process is not replaced regularly.** It is replaced only after a failure, as before.

## What the systems count

| | Windows job object | Linux `RLIMIT_DATA` |
|---|---|---|
| Counted | All memory that the process has committed, even if it was never used | Private memory that the process can write, even if it was never used |
| Not counted | Files that are only read, such as libraries | Shared memory, files that are only read, and the stack |
| After the start | 19 MB | 25 MB |
| 1 MB of valid nested brackets | 415 MB | 402 MB |
| At the limit | The allocation fails | The allocation fails |
| If the application has a limit itself | Its job object contains ours, and the strictest limit counts | The process inherits it, and the lower value counts |

The same number means nearly the same on both, so one setting is enough. Neither limits the memory
that is used in RAM. That is usually lower, because a process can reserve memory without using it.

Version 4.7 of the Linux kernel, from 2016, is the first that counts memory from `mmap` in
`RLIMIT_DATA`. Older ones would confirm the limit and not enforce it completely. The same is true if
the kernel was started with `ignore_rlimit_data`. The application does not detect this.

### Other systems

If Python has no `resource` module or no `prlimit`, for example on macOS, the parser does not start and
the error says so. It never continues without a limit. Tests remove both to check this.

## Measurements

Made on the laptop of ADR 0012 on 2027-01-01. Linux is Ubuntu in WSL with Python 3.12.15 and the
packages of `uv.lock`. **These are the highest values that were measured, not guaranteed maximums.**
"Counted" is the value that the limit applies to. On Linux it was read every 10 ms, so short peaks can
be missing.

### Without our limit

| Files | Windows, counted | Linux, counted | Linux, RAM |
|---|---|---|---|
| Flask, 83 files | 21 MB | 27 MB | 33 MB |
| FastAPI, 1,257 files | 27 MB | 32 MB | 38 MB |
| Django, 2,943 files | 33 MB | 38 MB | 44 MB |
| CPython, 2,387 files | 41 MB | 44 MB | 49 MB |
| 1 MB of `f(x)` lines | 255 MB | 252 MB | 259 MB |
| 1 MB of nested brackets, valid | 415 MB | 402 MB | 408 MB |
| 1 MB of random `[`, `)` and `a` | 690 MB | 679 MB | 620 MB |
| 1 MB of random `[` and `.` | **912 MB** | **904 MB** | 618 MB |

The repositories were measured with the limit of 512 MB, which none of their files reached. 31 other
files of about 1 MB or less, valid and hostile ones, needed up to 339 MB on Windows, and up to 345 MB of RAM on Linux.

### With a limit

| Limit | `f(x)` lines | Nested brackets | Two random files |
|---|---|---|---|
| 256 MB | Linux: complete. Windows: complete in one of two runs | Fails | Fail |
| 384 MB | Complete | Fails | Fail |
| **512 MB** | Complete | Complete | Fail |
| 640 MB | Complete | Complete | Fail |

- 512 MB is the lowest of these limits with which all valid files were parsed.
- The counted memory never exceeded a limit.
- Setting and checking the limit took 0.2 ms on Windows and below 0.1 ms on Linux.
- Starting a process took 0.7 seconds on Windows and 0.3 on Linux.

Linux was also measured with Python 3.14.4, outside the supported version. The counted values after
the start were 4 MB higher, and the large files needed the same, within 2 MB.

### Memory that stays in use

| | After the start | After 1 MB of nested brackets | After the next small file |
|---|---|---|---|
| Windows, counted | 19 MB | 21 MB | 20 MB |
| Linux, counted | 25 MB | 401 MB | 400 MB |

On Linux, the C library keeps the memory for later files. It stays until the process ends, but it did
not grow with more files, and the limit applies to it too. Regular replacement would give it back
earlier and would cost one start each time. It would not lower the highest use.

## A crash at the limit

In nearly all runs at the limit, native code used an invalid address, and the process ended with an access violation (`0xC0000005`) on Windows and a segmentation fault on
Linux. This is the same as any other crash in native code. If Python itself needs the memory, there is
a `MemoryError` and exit code 1. A code such as `out_of_memory` would therefore be a guess.

## Combined memory for issue 32

This limit covers only the parser process. Issue 32 must plan the memory of the application too,
because both exist at the same time. On Linux, the parser can still hold its highest value while the
application works. Known values for one ingestion:

| Part | Memory | Kind of number |
|---|---|---|
| Parser process | 512 MB | Hard limit |
| Application with the tokenizer, before a file | 57 MB | Measured ([ADR 0015](0015-token-limit-and-splitting.md)) |
| Checking a wrong answer, above that | up to 222 MB | Highest measured ([ADR 0016](0016-checking-parser-answers.md)) |
| Chunking a hostile file, above that | up to 183 MB | Highest measured (ADR 0015) |

Checking and chunking follow one another. So one ingestion needs about 790 MB in the worst measured
case, without the source itself, the database and chunks that are collected. Ingestions at the same
time each need their own parser process, and the memory for checking and chunking also adds up. Issue
32 decides how many may run together. No number is set here.

## Alternatives

- **`RLIMIT_AS` on Linux:** counts the complete address space, so also shared memory. It includes about
  100 MB of libraries and reserved addresses, which depend on the version of Python. The same setting
  would mean something else on each system.
- **Control groups on Linux:** count the RAM that is really used, for several processes together. They
  need rights or a service manager that a normal local start does not have. They fit the deployment in
  M13, in addition to this limit. They were not tested here.
- **`RLIMIT_RSS`:** has no effect on current Linux kernels.
- **A limit set by the parser process itself:** the application would depend on the code that it does
  not trust, and could not confirm it.
- **Watching the memory from the application:** a file can need hundreds of megabytes between two checks.
- **`malloc_trim` after every file:** gives memory back on Linux, but only with the GNU C library, and it
  does not lower the highest use.

## Consequences

- One file can no longer use up the memory of the machine. It costs one failed file and one start.
- A valid file can fail if it needs more than the limit. This is possible with unusual code near 1 MB. If
  `CODERAG_MAX_FILE_MB` is raised, this limit may need to be raised too.
- If the limit is too low for the start, there is a clear error. If it is only a little higher, the
  process starts but many files fail with `parser_crashed`.
- It is a limit against accidents and hostile files, **not a security sandbox**. An attacker who controls
  the process could start other processes, each with its own limit, or use shared memory on Linux. With
  the right `CAP_SYS_RESOURCE`, for example as root, the process could also raise its limit.
- CI runs on Linux only. The tests for Windows run on the owner's laptop.
