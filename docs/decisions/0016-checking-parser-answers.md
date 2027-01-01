# ADR 0016: Checking the answers of the parser process

- **Status:** Accepted
- **Date:** 2027-01-01

## Context

The parser process handles untrusted files in native code, so an attacker could take it over and send
any answer ([ADR 0012](0012-isolated-source-parser.md)). An answer has at most 2 MiB, but checking a
wrong one could need far more:

- Pydantic collects every error before it reports them. 2 MiB of empty definitions gave millions of
  errors, 4.5 GB and 16 seconds ([ADR 0014](0014-chunk-spans-and-hashes.md)).
- It ignores all but the last value of a repeated key. So an answer could look different to another
  reader.
- Its error messages contain a part of the input, which could be source text.

## Decision

1. **Every list stops at its first wrong entry,** with `FailFast` of Pydantic. So does every position,
   which has exactly two offsets.
2. **Every list has a limit while it is read,** from the existing numbers: 10,000 for definitions,
   imports, module-level names and the decorators of one definition, 100 for diagnostics, and 50,000
   for statements. All symbols of a file together still have the limit of 10,000.
3. **The keys of every object are checked before Pydantic reads the answer.** `json.loads` calls a
   function for each finished object, and that function rejects repeated, unknown and missing keys.
   Reading stops there. The parser always sends every key, so only six combinations are right.
   Pydantic still decides whether the values are right and whether an object is at its place.
4. **The text of errors contains nothing of the answer.** Pydantic hides the input, and wrong keys are
   rejected before it could name them. `ValidationError.errors()` still has the input, so never log it.
5. The format of the messages and the limit of 2 MiB stay as they are. There is no new number.

After a wrong answer, the file fails with `invalid_response`, the process is stopped and the next file
gets a new one, as before.

## Measurements

Made on the laptop of ADR 0012 with Python 3.12 and Pydantic 2.14.4. Each answer was created before and
read from a file in a new process. Memory is the highest use above that before the check. The values
are the median of three runs, or of five for the valid answer. The old code was only measured with 256
KB of wrong answers, because larger ones can use up the memory of the laptop.

| Answer | Old, 256 KB | New, 256 KB | New, 2 MiB |
|---|---|---|---|
| Empty definitions | 376 MB, 692 ms, 698,704 errors | below 1 MB, 0.1 ms, 1 error | 2 MB, 0.8 ms |
| Empty imports | 247 MB, 461 ms, 524,028 errors | below 1 MB, 0.1 ms, 1 error | 2 MB, 0.8 ms |
| Empty module-level names | 190 MB, 335 ms, 349,352 errors | below 1 MB, 0.1 ms, 1 error | 2 MB, 0.8 ms |
| Empty diagnostics | 97 MB, 199 ms, 174,676 errors | below 1 MB, 0.2 ms, 1 error | 2 MB, 1.1 ms |
| Wrong decorators | 68 MB, 137 ms, 130,943 errors | 5 MB, 17 ms, 1 error | 35 MB, 146 ms |
| Numbers as definitions | 60 MB, 103 ms, 131,007 errors | 5 MB, 18 ms, 1 error | 34 MB, 148 ms |
| Diagnostics with wrong values | 17 MB, 71 ms, 24,952 errors | 3 MB, 19 ms, 2 errors | 21 MB, 154 ms |
| Definitions with wrong values | 12 MB, 24 ms, 18,544 errors | 2 MB, 9 ms, 8 errors | 10 MB, 66 ms |
| Unknown keys in a definition | 12 MB, 20 ms, 21,823 errors | 6 MB, 11 ms, 1 error | 39 MB, 135 ms |
| Unknown keys in the report | 9 MB, 14 ms, 21,834 errors | 6 MB, 11 ms, 1 error | 40 MB, 135 ms |
| Repeated key in the report | 3 MB, 2 ms, **accepted** | 3 MB, 7 ms, 1 error | 26 MB, 74 ms |
| Wrong statements | 3 MB, 2 ms, 1 error | 3 MB, 4 ms, 1 error | 17 MB, 36 ms |
| Deep nesting | below 1 MB, 0.1 ms, 1 error | 1 MB, 0.8 ms, 1 error | 3 MB, 2 ms |
| Long texts, keys and numbers | 1 MB, 1 ms, 1 error | 1 MB, 1 ms, 1 error | 6 MB, 12 ms |
| **Lists inside lists as the outcome** | 28 MB, 118 ms, 1 error | 28 MB, 182 ms, 1 error | **222 MB, 1,214 ms** |

Nearly the largest valid answer (1.9 MB) needed 43 MB with the old and the new code, and 410 instead of
350 ms.

### Memory that is still needed

**222 MB is the highest peak that was measured, and not a guaranteed maximum.** 72 more answers of 2
MiB, with lists, texts and numbers at six places, needed less or the same. Another answer could need
more. There are two steps, one after the other:

- **Check of the keys:** `json.loads` keeps the lists and values of an object until the object is
  complete. Only then can it be rejected or become `None`. The highest peak was 83 MB, with lists
  inside lists. A rejected object with unknown keys needed up to 40 MB, because all of its keys are
  read first.
- **Validation:** Pydantic reads the complete JSON into its own structure before it checks the first
  value. `FailFast` limits the number of errors, but not this structure. If a simple value such as the
  outcome is a large list instead, more memory is needed for that value, and this gave the 222 MB.

In both steps, the limit of 2 MiB for an answer limits the memory. Repeated errors no longer multiply
it.

The reports of 6,668 files of Flask, FastAPI, Django and CPython were the same as before. Reading
all of them took 8.6 instead of 7.3 seconds.

## Alternatives

Ways to handle unknown and repeated keys. The first two columns are for the step alone, with 2 MiB of
unknown keys in one definition and with the largest valid answer:

| Way | Unknown keys | Valid answer | Reason |
|---|---|---|---|
| Only Pydantic with `FailFast` | 93 MB, 189 ms, 174,740 errors | 29 MB, 80 ms | Accepts repeated keys |
| **Keys with `json.loads`** | 33 MB, 192 ms | 4 MB, 58 ms more | Chosen. A complete JSON reader decides |
| Own scan of the bytes for keys | below 1 MB, below 1 ms | below 1 MB, 145 ms more | Less memory for wrong answers, but it needs its own rules for JSON |
| Write the report again and compare | 93 MB, 201 ms, 174,740 errors | 29 MB, 98 ms with Pydantic | Finds repeated keys, but only after the expensive part |
| Messages without keys | not measured | not measured | A larger change of the protocol, not needed now |

A lower limit for the message would reject valid files, because their answers can have nearly 2 MiB.

## Consequences

- A new kind of object in the answer must be added to `KEYS` in `report_reader.py`. Otherwise every
  answer with it is rejected, and tests fail.
- The JSON is read twice. This costs about 0.06 seconds for the largest valid answer.
- A wrong answer can still need much more memory than its size for a moment, up to 222 MB in the
  measurements. Less would need another format or a lower message limit.
- Reading the answer is not part of the time limit for parsing. The slowest answer that was measured
  took 1.2 seconds.
- These checks do not show that an answer is right, only that it fits the file, as
  [ADR 0013](0013-symbols-and-imports.md) says.
