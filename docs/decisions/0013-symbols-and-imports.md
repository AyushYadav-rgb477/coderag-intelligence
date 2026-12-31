# ADR 0013: Symbols and imports of Python files

- **Status:** Accepted
- **Date:** 2026-12-31

## Context

Chunks need the definitions of a file, and the dependency graph needs its imports. Both come from a
syntax tree that must not leave the parser process
([ADR 0012](0012-isolated-source-parser.md)). That process runs native code on untrusted files, so
the application cannot simply believe what it returns. ADR 0012 also left the size of the response
open.

## Decision

### Where the work happens

1. **The parser process sends positions, not names.** For each symbol it returns kinds, flags, byte
   ranges and the number of the surrounding definition. The application reads names from the original
   source at these positions, and calculates qualified names, occurrence numbers and lines itself.
2. **The application checks every report** before it uses it, see [Validation](#validation).
3. **No recursion and no complete lists of child nodes.** Extraction walks through the tree with
   cursors, because a hostile file can nest or repeat code almost without limit.

### Definitions

4. **Qualified names** are the ones Python uses: `Outer.Inner.method`, and
   `function.<locals>.helper` for a definition inside a function.
5. **Occurrence numbers** count definitions with the same qualified name in one file, in source order
   from 1, whatever their kind. A property and its setter are `A.size` 1 and 2. If a file defines
   class `A` twice, and each has a method `f`, these are `A.f` 1 and 2.
6. **Ranges** are the original bytes. A definition starts with its first decorator. It ends where
   Tree-sitter ends it: with the last statement, or with later comments that are indented at least
   like the body, even after empty lines. Comments with less indentation do not belong to it.
   In a file with CRLF, a range that ends with a comment includes the `\r` but not the `\n`.
   The signature goes from `async`, `def` or `class` to the colon and can have several lines.
7. **Kinds** are function, class, method, class method, static method, and the getter, setter and
   deleter of a property. They come only from the names of the decorators: `classmethod`,
   `staticmethod`, `property` and `cached_property`, also after a dot as in
   `functools.cached_property`, and `name.setter` above a method with the same name. Parentheses, as
   in `@(staticmethod)`, change nothing. If several decorators are known, the first one decides.
8. **Docstrings** are plain strings that are the first statement of a definition, also if they are
   written in several parts. Parentheses around them are allowed and are not part of the range.

### Imports and module-level names

9. **Imports:** one entry for each imported name, with module, number of leading dots, name, alias,
   the statement and the surrounding definition. They are not resolved to files.
10. **Module-level names:** simple, annotated, chained and unpacking assignments and type aliases
    outside every function and class. Names inside `if`, `for`, `while`, `try`, `with` and `match`
    are marked as conditional. `__all__` is a name like any other, and its value is not read.
    Names inside functions and classes are not recorded, and neither are the targets of `for`,
    `with`, `except`, `del`, `:=` and `+=`, attributes or items.

### Limits

| Limit | Value | Diagnostic |
|---|---|---|
| Symbols of one file | 10,000 | `too_many_symbols` |
| Characters of a qualified name, module, alias or other name | 1,000 | `name_too_long` |
| Response of the parser process | 2 MiB | `response_too_large` |

- Each definition, decorator, imported name (with its alias) and module-level name counts as one
  symbol. `from a import b as c, d` counts as two, and `a = b = 1` too.
- The parser process checks the number and the names before it keeps a symbol, and the size of the
  finished JSON text before it sends it. The application checks all three again.
- Python allows spaces and continued lines around the dots of a module name. They are removed before
  the characters are counted. Such text can be as long as the file, so each process reads the module
  only once for each statement. The names of an import statement must not overlap, so even a wrong
  report cannot make the application read the same text again and again.
- Names of decorators are not recorded, so they have no limit.
- A file above a limit **fails as a whole**. A report with only some of its symbols would look
  complete.
- The parser process may report only these three failures. It has worked correctly then and is kept.
  If it announces a larger response, the application does not read it and replaces the process.

The 2 MiB replace the 64 KiB of ADR 0012.

### Validation

A report is rejected as `invalid_response` unless:

- every range is inside the file, and every parent comes before its child, so there are no cycles;
- a child lies inside its parent and after its parent's name, and siblings do not overlap;
- decorators, signature, name and docstring lie in the right order inside their definition;
- functions directly inside a class, and only these, are methods;
- there is a valid name at each position of a name;
- imports and module-level names are in source order and complete, and all names of a
  `from ... import` statement have the same module.

**This proves that a report fits the file, not that it is right.** If the parser process returned
the position of the keyword `import` as a name, nobody would notice. Correct extraction is what the
tests and the evaluation below are for.

## Evaluation

Python's own `ast` module parsed the same files as an independent second opinion. The repositories
and commits are those of ADR 0012, with all `.py` files up to 1 MB, using Python 3.12.

**Method.** For each file that both could parse, these entries were compared as multisets:

- Definitions: qualified name, function, class or method, `async`, first line with and without
  decorators, last line, number of decorators, and first and last line of the docstring.
- Imports: module, dots, name, alias, first and last line.
- Module-level names: name, kind and line.

`ast` ignores comments, so trailing comments and empty lines were removed from the last line first.

**Files.** A file agrees if all of its entries are equal.

| Repository | Files | Agree | Differ | Partial, not compared | Rejected by `ast`, not compared |
|---|---|---|---|---|---|
| Flask | 83 | 83 | 0 | 0 | 0 |
| FastAPI | 1,257 | 1,257 | 0 | 0 | 0 |
| Django | 2,943 | 2,942 | 0 | 1 | 0 |
| CPython | 2,387 | 2,263 | 0 | 112 | 12 |

**Symbols.** The number of files says little about symbols, because many files have few of them.

| Repository | Definitions | Imported names | Module-level names | Missing or additional |
|---|---|---|---|---|
| Flask | 1,622 | 675 | 138 | 0 |
| FastAPI | 7,670 | 6,031 | 1,365 | 0 |
| Django | 44,301 | 19,551 | 3,057 | 0 |
| CPython | 90,695 | 20,077 | 8,358 | 0 |

What this does not show:

- **Files with syntax errors were not compared**, because `ast` returns nothing for them. The
  accuracy there is not known.
- `ast` does not say what a decorator means. For the comparison of method kinds, a script applied
  point 7 to the `ast` tree. All 144,288 definitions agreed, except for one in CPython with both
  `@classmethod` and `@property`, where the script used the last decorator instead of the first.
- Both programs follow the same written rules of this record, so a wrong rule would not be found.
- In 183 files, the last line of a definition differs from `ast` before trailing comments are
  removed. That follows from point 6.

The start and end bytes of all 20,916 docstrings in the compared files were equal too.

These repositories contain few unusual spellings. So 26,401 valid files were generated, with random
parentheses around decorators and docstrings, and random spaces in module names. The kinds of their
79,203 methods, the bytes of their 25,309 docstrings and their imports agreed with `ast`.

About 540,000 random mixes of Python tokens gave no report that the application rejected. Nearly all
of them have syntax errors.

**Size and time** on the laptop of ADR 0012, in one process without isolation:

- The largest response of the four repositories has 321 KB. A file of 1 MB with 10,000 async methods
  with docstrings gives 1.6 MB.
- Django needs 4.4 seconds for parsing and 2.7 seconds for the extraction.
- In 13 kinds of hostile 1 MB files, extraction took at most 2.4 seconds. It is part of the existing
  time limit of 10 seconds for one file.

## Alternatives

- **Send names and qualified names:** simpler to read, but the application would have to trust text
  that untrusted input can influence. A qualified name also repeats the names of all its parents.
- **Python's `ast` instead of Tree-sitter:** exact for valid files, but it returns nothing for a file
  with one syntax error and knows only Python.
- **Tree-sitter queries:** short patterns, but qualified names, docstrings and conditions need the
  surrounding nodes, and the limits could only be checked afterwards.
- **Keep the first 10,000 symbols:** the missing rest could be overlooked in search and in the graph.

## Consequences

- Issue 30 can build chunks from exact ranges, and M5 can resolve imports without parsing again.
- Kinds describe the source, not the behavior. A decorator with another name, or a name that was
  assigned again, is not recognized. `__new__` is a method.
- A partial file can miss symbols or contain wrong ones. After `from a import` without a name,
  Tree-sitter takes the first word of the next line as the name. Methods below a broken `class` line
  can appear as functions.
- If the first line of a function is broken, its body seems to be at the module level. In files with
  errors, only assignments that start their line therefore count as module-level. This also skips the
  second one in `a = 1; b = 2`.
- Tree-sitter and Python know different versions of Unicode. Characters outside ASCII are accepted in
  names without a check. Names are not normalized, so two spellings that Python treats as one name
  stay different.
- The memory of the parser process still has no limit. Issue 36 must solve that.
