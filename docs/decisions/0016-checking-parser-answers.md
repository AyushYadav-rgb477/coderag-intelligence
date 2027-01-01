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

1. **Every list stops at its first wrong entry,** with `FailFast` of Pydantic.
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

Made on the laptop of ADR 0012 with Python 3.12 and Pydantic 2.14.4. Each answer was read in a new
process. Memory is the highest use above that before reading. The old code was only measured with
256 KB, because larger answers can use up the memory of the laptop. The values for unknown and repeated
keys are too high, because they include memory from creating the answer.

| Answer | Old, 256 KB | New, 256 KB | New, 2 MiB |
|---|---|---|---|
| Empty definitions | 375 MB, 0.82 s, 698,704 errors | 7 MB, 1 error | 61 MB, below 0.01 s |
| Empty imports | 247 MB, 0.49 s, 524,028 errors | 7 MB, 1 error | 61 MB, below 0.01 s |
| Empty module-level names | 190 MB, 0.31 s, 349,352 errors | 7 MB, 1 error | 61 MB, below 0.01 s |
| Empty diagnostics | 96 MB, 0.20 s, 174,676 errors | 7 MB, 1 error | 61 MB, below 0.01 s |
| Wrong decorators | 67 MB, 0.13 s, 130,943 errors | 11 MB, 1 error | 92 MB, 0.12 s |
| Numbers as definitions | 59 MB, 0.09 s, 131,007 errors | 11 MB, 1 error | 92 MB, 0.14 s |
| Definitions with wrong values | 11 MB, 0.02 s, 18,544 errors | 1 MB, 8 errors | 10 MB, 0.06 s |
| Unknown keys in a definition | 11 MB, 0.02 s, 21,823 errors | 5 MB, 1 error | 38 MB, 0.13 s |
| Unknown keys in the report | 8 MB, 0.01 s, 21,834 errors | 5 MB, 1 error | 37 MB, 0.14 s |
| Repeated key | 2 MB, **accepted** | 3 MB, 1 error | 27 MB, 0.07 s |
| Wrong statements, or a range with many parts | 5 MB, 1 error | 5 MB, 1 error | 46 MB, 0.03 to 0.09 s |
| Deep nesting, long texts, keys and numbers | below 1 MB, 1 error | 1 MB, 1 error | 6 MB, 0.01 s |
| Nearly the largest valid answer, 1.9 MB | 43 MB, 0.34 s (1.9 MB) | | 43 MB, 0.38 s (1.9 MB) |

Nothing measured needs more than 92 MB. That is the memory for reading 2 MiB of JSON itself, which
happens before any check of values.

The reports of 6,668 files of Flask, FastAPI, Django and CPython were the same as before. Reading
all of them took 8.6 instead of 7.3 seconds.

## Alternatives

Ways to handle unknown and repeated keys, with 2 MiB of unknown keys in one definition and for the
largest valid answer:

| Way | Unknown keys | Valid answer | Reason |
|---|---|---|---|
| Only `FailFast` | 231 MB, 1.1 s, 216,700 errors | no extra time | Accepts repeated keys |
| **Keys with `json.loads`** | 47 MB, 0.16 s | +0.05 s | Chosen. A complete JSON reader decides |
| Own scan of the bytes for keys | 29 MB, below 0.01 s | +0.18 s | Faster for wrong answers, but it needs its own rules for JSON |
| Write the report again and compare | 293 MB, 1.5 s | +28 MB for the whole check | Finds repeated keys, but only after the expensive part |
| Messages without keys | not measured | not measured | A larger change of the protocol, not needed now |

These rows are from a comparison before the implementation, so they differ a little from the table
above.

A lower limit for the message would reject valid files, because their answers can have nearly 2 MiB.

## Consequences

- A new kind of object in the answer must be added to `KEYS` in `report_reader.py`. Otherwise every
  answer with it is rejected, and tests fail.
- The JSON is read twice. This costs about 0.05 seconds for the largest answer.
- A wrong answer can still need up to 92 MB for a moment. Less would need another format or a lower
  message limit.
- Reading the answer is not part of the time limit for parsing. Its time is now bounded by the
  message limit.
- These checks do not show that an answer is right, only that it fits the file, as
  [ADR 0013](0013-symbols-and-imports.md) says.
