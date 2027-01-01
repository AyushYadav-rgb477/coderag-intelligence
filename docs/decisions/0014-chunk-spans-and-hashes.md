# ADR 0014: Chunk spans and hashes

- **Status:** Accepted. The chunker version, the fixed part number of point 10 and point 16 for failed
  files are superseded by [ADR 0015](0015-token-limit-and-splitting.md)
- **Date:** 2027-01-01

## Context

[ADR 0007](0007-chunking-and-identity.md) decides that chunks follow the syntax tree and have a
stable identity. It leaves three things open:

- A class chunk leaves out the bodies of its methods, so it is not one continuous part of the file.
- "SHA-256 of the exact source bytes" has no clear meaning for a chunk with several parts.
- A function inside another function could be stored twice.

## Decision

This record **supersedes two parts of ADR 0007**: the definition of the content hash, and point 1 of
its chunking rules for functions inside other functions. The rest of ADR 0007 stays valid.

### Chunks

1. **Kinds:** `function`, `method`, `class` and `module`. Properties, class methods and static
   methods are all `method`, so adding `@staticmethod` keeps the identity.
2. **Functions and methods** are one chunk with their decorators, signature and body.
3. **Exception for nested definitions:** functions and classes inside a function have no chunk of
   their own. They stay in the chunk of the outermost function, because their code would otherwise
   be stored twice.
4. **Every chunk lists its definitions,** as positions in the parse report. The first one is the
   definition of the chunk itself, and the others are nested inside it. Every definition belongs to
   exactly one chunk, so a nested one can always be found.
5. **Classes** have everything except the code after the signature of each method and of each class
   directly inside them. Those have their own chunks. Their decorators and signatures are therefore
   in two chunks. Comments after the colon of a signature belong to the body.
6. **Module:** all code outside functions and classes is one chunk. Several module chunks would get
   new numbers whenever a function is added between them. Code with syntax errors that is not part
   of a definition is here too, so it can still be found.

A file without code or comments has no chunks. Together, the chunks of a file contain every byte
except white space between them and a byte order mark.

### Source spans

7. A span is a range of the original file, with its first byte, the byte after its end, and its
   first and last line. The spans of a chunk are in order, not empty and do not overlap.
   - **The exact text of a citation** comes only from the bytes of each span in the original source.
     It never includes code that was left out.
   - **Line numbers** are for navigation, such as a link that opens the file at the right place. They
     name whole lines, so they can include code outside the span, for example the body of a method
     that is on the same line as its signature. Never create the text of a citation from them.
8. A span includes the indentation of its first line. It does not start with blank lines and does
   not end with white space.

### Values

| Value | Definition |
|---|---|
| Identity | Framed SHA-256 of repository URL, path, kind, qualified name, occurrence number and part number |
| Content hash | Framed SHA-256 of the original bytes of each span |
| Embedding input hash | SHA-256 of the embedding text in UTF-8 |
| Source version | The commit SHA. It is not part of any hash |
| Chunker version | `CHUNKER_VERSION` in `backend/app/chunking/chunks.py`, now 1 |

9. **Framed** means that each value has its length in front of it, as 8 bytes with the highest
   first. Without the length, `ab` and `c` would give the same hash as `a` and `bc`. This is the
   same rule for chunks with one span, so there is only one definition.
10. Texts are in UTF-8, and numbers are decimal digits. A module chunk has an empty name and
    occurrence 1. The part number is 1 until issue 31 splits large chunks.
11. **Chunker version:** increase it with every change that can give another chunk, identity, hash
    or embedding text for the same file. A test with fixed values fails then. Stored chunks of an
    older version need a full reindex, as ADR 0007 says.

### Embedding text

```text
File: app/models.py
Symbol: User.save

    def save(self):
        ...
```

12. The `Symbol` line is missing for a module chunk. An empty line ends the header.
13. **One line feed separates two spans.** It is only in the embedding text, never in the source,
    the spans or the content hash. Every span after the first starts on a new line of the file,
    except after a syntax error.
14. CRLF becomes LF, so a file with different line endings needs no new embedding. Other characters
    stay. Bytes that are not UTF-8 become text such as `\xff`.
15. Chunks do not store their text. It is created for one chunk at a time.

### Where it runs

16. Chunks are created in the application, from the parse report and the original source. They need
    no syntax tree, so the parser process and its messages stay as they are. A file whose parsing
    failed is rejected here. Its chunks are a task of issues 31 and 32.

## Measurements

Made on the laptop of ADR 0012 with Python 3.12, using the commits named there and all `.py` files
up to 1 MB.

| Repository | Files | Chunks | Nested definitions | Text compared with the source | Most spans | Time for chunking |
|---|---|---|---|---|---|---|
| Flask | 83 | 1,007 | 695 | +4.5 % | 35 | 0.04 s |
| FastAPI | 1,257 | 7,192 | 1,534 | +7.1 % | 34 | 0.2 s |
| Django | 2,943 | 41,869 | 4,755 | +7.8 % | 257 | 1.2 s |
| CPython | 2,387 | 79,019 | 20,602 | +5.9 % | 352 | 2.1 s |

- In every file, all bytes were in a chunk except white space and the byte order mark, each
  definition was in one chunk, and all identities were different.
- A new comment at the top changed no identity and no hash of the other chunks, in all 6,557
  complete files. Changing LF to CRLF changed no identity and no embedding input hash, in all 6,556
  complete files without `\r`.
- The largest chunk has 655 KB. Nearly all of it is one dictionary at the module level of CPython's
  `pydoc_data/topics.py`.

**Application process with hostile files.** The answer of the parser was created before, in another
process. Memory is the highest use above that of the started process, for reading the report and
chunking together.

| File | Symbols | Time | Memory |
|---|---|---|---|
| 1 MB, class with about 10,000 methods | 9,988 | 0.6 s | 51 MB |
| 10,000 functions | 10,000 | 0.5 s | 41 MB |
| Class with a name of 900 characters and 9,999 methods | 10,000 | 0.5 s | 55 MB |
| 150 nested classes, 66 times | 9,900 | 0.6 s | 41 MB |
| 90 nested functions, 111 times | 9,990 | 0.3 s | 42 MB |
| 1 MB, 9,700 functions with invalid UTF-8 | 9,700 | 0.6 s | 38 MB |
| 1 MB of nested brackets, or of spaces | 0 | below 0.1 s | 3 MB |
| 1 MB of invalid UTF-8 | 0 | 0.2 s | 11 MB |
| Path of 1 MB and about 10,000 methods | 9,988 | 0.6 s | 52 MB |

The limits for file size and symbols already bound this work, so this record adds no new limit. Most
of the memory is the parse report itself.

**A wrong answer of the parser process is different.** 2 MiB of empty objects in the list of
definitions made the application use 4.5 GB for 16 seconds, because Pydantic collects every error.
No source file can cause this. It needs a parser process that an attacker already controls. It is
part of the report check from [ADR 0013](0013-symbols-and-imports.md) and not of chunking. In a
test, stopping at the first error (`FailFast`) reduced it to 49 MB and 0.02 seconds.
[ADR 0016](0016-checking-parser-answers.md) solves this.

## Alternatives

- **Own chunks for nested functions:** they could be found more directly, but their code would be
  embedded twice, and a closure is hard to understand without the function around it.
- **One module chunk for each continuous part:** shorter chunks, but unstable numbers.
- **Plain SHA-256 for one span and another rule for several:** keeps ADR 0007 for most chunks, but
  two rules are easier to get wrong.
- **A marker such as `...` between spans:** shows that code is missing, but costs tokens for every
  method, and the limit is 512.
- **Chunking in the parser process:** keeps all work on the source in one place, but the application
  would have to check much more of its answer.

## Consequences

- Changing the body of a method changes only the chunk of the method. Changing its signature or
  decorators also changes the class.
- Adding an import changes only the module chunk.
- Changing a nested function changes the chunk of the outermost function.
- Chunks with the same name, path and text, such as two equal functions, have the same hashes. Their
  identities differ by the occurrence number.
- Chunks can be larger than the embedding model allows until issue 31 splits them. Nothing may embed
  them before that.
- White space that is left out changes no hash, for example blank lines between two methods. The
  lines of the spans still change.
- The names of repositories and files are part of the identity, so renaming creates new chunks, as
  in ADR 0007.
- A path can contain a line break, so the header of the embedding text is no reliable format to read
  back.
