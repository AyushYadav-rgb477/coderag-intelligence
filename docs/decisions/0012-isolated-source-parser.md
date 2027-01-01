# ADR 0012: Isolated source parser

- **Status:** Accepted. The 64 KiB of point 6 and the causes of `failed` are superseded by
  [ADR 0013](0013-symbols-and-imports.md), and point 7 about the memory limit by
  [ADR 0017](0017-parser-memory-limit.md)
- **Date:** 2026-12-31

## Context

Tree-sitter ([ADR 0001](0001-core-technology-stack.md)) is native code that reads untrusted files.
A crash in it ends its process, and Python cannot catch that. Some files keep it busy for minutes.
Neither may stop the ingestion of the other files.

A syntax tree exists only in the memory of the process that created it. It cannot be sent to another
process.

## Decision

1. **Versions:** `tree-sitter` 0.27.0 and `tree-sitter-python` 0.25.0, pinned exactly. Both have the
   MIT license. The grammar uses ABI version 15, and this Tree-sitter supports 13 to 15. A test
   checks this.
2. **Interface:** callers use `SourceParser.parse(source, language)` and get a plain-data report.
   M9 adds languages without changing them.
3. **One reusable process:** `ParserProcess` keeps one parser process for many files. It is replaced
   after a crash, a timeout or a wrong answer. Syntax trees stay in this process, so issues 29 and 30
   extract symbols and chunks there.
4. **Time limit:** `CODERAG_PARSE_TIMEOUT_SECONDS`, 10 seconds by default, for one file including
   sending and receiving. Starting the process and stopping it may each take the same time again.
   The application enforces it from outside and ends the process.
5. **No processes left behind:** the parser process ends when its input pipe closes. If the
   application is gone while the parser hangs, a native timer in the parser process ends it after
   twice the time limit.
6. **Messages:** a fixed header with a marker, the request number and the length, then the content.
   Responses are JSON of at most 64 KiB, and the application validates every field. It also checks
   that the lines of each diagnostic match its bytes in the original source. The process gets none
   of the application's environment variables, because they can hold secrets. The 64 KiB are enough
   for 100 diagnostics. Issues 29 and 30 must review this limit before they return symbols and
   chunks.
7. **Memory:** the tree is released before the response is sent. There is no memory limit yet. See
   [Memory](#memory).

### Outcomes

| Outcome | Meaning | Diagnostics |
|---|---|---|
| `complete` | The whole file follows the grammar | None |
| `partial` | There is a tree, and parts of it are errors | `syntax_error` and `missing_token`, with bytes and lines |
| `failed` | There is no tree | One of `timeout`, `parser_crashed` and `invalid_response`, without a position |

A report holds the first 100 diagnostics and the number of all of them. It never contains source
text. If the parser process cannot be started or stopped, that is an exception and not a failed file.

## Measurements

Made on the owner's laptop (AMD Ryzen 7 5700U, Windows 11, Python 3.12) on 2026-12-31, with the code
of this decision. All `.py` files of up to 1 MB were read from Git objects first, and then parsed one
after another. "Same process" is parsing and creating the report without isolation. The table shows
the slower of two runs, and one run for CPython. Both ways gave equal reports for every file.

| Repository | Commit | Files | Same process | Isolated | Slowest file | Partial |
|---|---|---|---|---|---|---|
| pallets/flask | `49943b5a94413a530761350f04e896f76e8d620e` | 83 | 0.09 s | 0.15 s | 12 ms | 0 |
| fastapi/fastapi | `0a3e1fb457630be2825290c25cb681d915560c32` | 1,257 | 0.73 s | 1.32 s | 36 ms | 0 |
| django/django | `f4fa8276dde1587cdc79d5eb6c97ab3122f680b7` | 2,943 | 2.85 s | 4.92 s | 65 ms | 1 |
| python/cpython | `6cb085117b7d03865b6e6d938599f7a6aca8a2ef` | 2,387 | 7.00 s | 8.97 s | 84 ms | 112 |

- Isolation costs about 0.7 ms for each file, and 0.6 seconds for each start of the process.
- An earlier run of the prototype on the same laptop took about three times as long. The cause is not
  known, so treat these times as approximate.
- 22 kinds of repetitive 1 MB files, such as only opening brackets, took up to 5.1 seconds in that
  earlier run.
- 125 files of 1 MB with random mixes of Python tokens, with four processes at the same time: two
  exceeded 10 seconds. In another run, one such file took 55 seconds and another more than 150.

### Memory

One megabyte of source does **not** guarantee a small tree.

| Case | Memory |
|---|---|
| Process after its start | 17 MB |
| Highest use with the four repositories | 34 MB |
| Highest use with the 22 repetitive files | 438 MB |
| Highest use seen with random files (`[` and `.` mixed) | 905 MB, after 5.5 seconds |

Six difficult files were parsed six times each in one process, on Windows and on Linux (Ubuntu in
WSL, Python 3.14):

- There was no steady growth. On Windows the highest use rose from 410 to 438 MB over the six rounds,
  and on Linux it stayed the same. Creating a new Tree-sitter parser for each file made no clear
  difference.
- Windows got the memory back after each file, down to about 20 to 30 MB.
- Linux did not. The process stayed at its highest value, 384 MB, until it ended. The C library keeps
  the memory for later use. Its function `malloc_trim` reduced 396 MB to 20 MB in one test.

[Issue 36](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/36) adds a hard limit
before issue 32 connects the parser to the ingestion. The owner approves the number first. Options to
evaluate there:

| Option | Effect | Cost |
|---|---|---|
| Hard memory limit for the process | The only option that limits the highest use. In a test on Linux with 300 MB, the parser crashed, which costs one file | A new number, and different code for Windows (job object) and Linux (`RLIMIT_AS`) |
| Replace the process after a number of files, or above a memory value | Limits how long memory is kept, not the highest use | A new number, and 0.6 s for each start |
| Call `malloc_trim` after each file | Same as above, without a new number | Works only with the GNU C library |

Until then, the time limit is the only thing that ends a growing parser, and it is not enough.

## Decisions for issue 32

These belong to the integration into the ingestion and are not made here:

- **Time for a whole repository.** 5,000 files with 10 seconds each would be about 14 hours. The
  existing limit of 120 seconds for reading and storing might also be too short with parsing.
- **Repeated failures.** Every crash costs a restart, and every timeout costs the full limit.
  Decide when to stop trying and what happens to the repository then.
- **Failed files.** The architecture plans to chunk them as plain text.

## Alternatives

- **Parse in the application's process:** fastest and simplest, but a crash or an endless file ends or
  blocks everything. Tree-sitter's own way to stop works only if the source is delivered through a
  callback, and it does not help with crashes.
- **One process for each file:** strongest separation, but 2,943 starts add about 27 minutes for
  Django.
- **Only a timer inside the parser process:** the application would depend on the code that it does
  not trust.
- **`multiprocessing`:** its messages use pickle by default, which can run code when it is read, and
  the process would inherit the application's environment.

## Consequences

- One hostile or unlucky file costs at most one failed file, and usually one restart.
- This is isolation against crashes and hangs, **not a security sandbox**. If a file could take over
  the parser through a bug in the native code, it would have the rights of the user who runs the
  application, including access to files and the network. M13 must consider this again.
- The grammar is behind the newest Python. A sample of 16 of the 112 partial CPython files all used
  the new `lazy import` statement. Old Python 2 code such as `print 'x'` is accepted without an error.
- Recovery is not perfect. An unclosed bracket can hide the definition after it. A partial file can
  therefore miss symbols without a diagnostic at their position.
- Tree-sitter hides some tokens, such as line breaks. If one is missing, the diagnostic has the range
  of the smallest visible code around it. Its own position is not known.
- Invalid UTF-8 is a syntax error in code, but not inside comments and strings. Issues 29 and 30 must
  not assume that the text of a complete file can be decoded.
- An error inside another error is counted separately.
- Lines end with `\n`, as in Git. A file that uses only `\r` is one line with errors.
