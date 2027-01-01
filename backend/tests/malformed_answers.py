"""Wrong answers of the parser process, in any size. No source file can cause them.

Each one repeats one kind of fault until it is nearly as large as requested.
"""

import json
from collections.abc import Callable

REPORT = {
    "outcome": "complete",
    "diagnostics": [],
    "diagnostic_count": 0,
    "definitions": [],
    "imports": [],
    "module_names": [],
    "statement_starts": [],
}
# These belong to the source ``def f(): pass``.
DEFINITION = {
    "kind": "function",
    "is_async": False,
    "parent": None,
    "range": [0, 13],
    "signature": [0, 8],
    "name": [4, 5],
    "docstring": None,
    "decorators": [],
}
NO_VALUES = {
    "diagnostics": {"code": 0, "range": 0},
    "definitions": dict.fromkeys(DEFINITION, "x"),
    "imports": dict.fromkeys(("parent", "range", "level", "module", "name", "alias"), "x"),
    "module_names": dict.fromkeys(("kind", "conditional", "range", "name"), "x"),
}
MARK = b'"@"'


def dumps(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def _repeat(report: bytes, item: bytes, size: int, separator: bytes = b",") -> bytes:
    """Put as many items as possible in the place of the mark."""
    before, after = report.split(MARK)
    count = (size - len(before) - len(after) + len(separator)) // (len(item) + len(separator))
    return before + separator.join([item] * count) + after


def _unknown_keys(report: bytes, size: int) -> bytes:
    before, after = report.split(MARK)
    keys = (b'"%07x":0' % number for number in range((size - len(report)) // 12))
    return before + b",".join(keys) + after


def _definition(**changes: object) -> bytes:
    return dumps(REPORT | {"definitions": [DEFINITION | changes]})


def _nested(opening: bytes, closing: bytes, size: int) -> bytes:
    report = dumps(REPORT | {"definitions": "@"})
    depth = (size - len(report)) // (len(opening) + len(closing))
    return report.replace(MARK, opening * depth + b"0" + closing * depth)


WITH_MARK = dumps(REPORT)[:-1] + b"," + MARK + b"}"

MALFORMED: dict[str, Callable[[int], bytes]] = {
    **{
        f"empty {name}": lambda size, name=name: _repeat(dumps(REPORT | {name: ["@"]}), b"{}", size)
        for name in NO_VALUES
    },
    **{
        f"wrong {name}": lambda size, name=name, item=item: _repeat(
            dumps(REPORT | {name: ["@"]}), dumps(item), size
        )
        for name, item in NO_VALUES.items()
    },
    "numbers as definitions": lambda size: _repeat(
        dumps(REPORT | {"definitions": ["@"]}), b"0", size
    ),
    "wrong decorators": lambda size: _repeat(_definition(decorators=["@"]), b"0", size),
    "wrong statements": lambda size: _repeat(
        dumps(REPORT | {"statement_starts": ["@"]}), b'"x"', size
    ),
    "objects as statements": lambda size: _repeat(
        dumps(REPORT | {"statement_starts": ["@"]}), b'{"start":1}', size
    ),
    "long range": lambda size: _repeat(_definition(range=["@"]), b'"x"', size),
    "unknown keys": lambda size: _unknown_keys(WITH_MARK, size),
    "unknown keys in a definition": lambda size: _unknown_keys(
        dumps(REPORT | {"definitions": ["@"]}).replace(MARK, dumps(DEFINITION)[:-1] + b',"@"}'),
        size,
    ),
    "repeated key": lambda size: _repeat(WITH_MARK, b'"imports":[]', size),
    "repeated key in a definition": lambda size: _repeat(
        dumps(REPORT | {"definitions": ["@"]}).replace(MARK, dumps(DEFINITION)[:-1] + b',"@"}'),
        b'"docstring":null',
        size,
    ),
    "deep lists": lambda size: _nested(b"[", b"]", size),
    "deep objects": lambda size: _nested(b'{"range":', b"}", size),
    # Of all the answers measured for ADR 0016, this one needs the most memory.
    "lists as outcome": lambda size: _repeat(dumps(REPORT | {"outcome": ["@"]}), b"[[[]]]", size),
    "long text": lambda size: dumps(REPORT | {"outcome": "x" * (size - 200)}),
    "long key": lambda size: WITH_MARK.replace(MARK, b'"' + b"x" * (size - 200) + b'":0'),
    "long number": lambda size: dumps(REPORT | {"diagnostic_count": "@"}).replace(
        MARK, b"9" * (size - 200)
    ),
    "long fraction": lambda size: dumps(REPORT | {"diagnostic_count": "@"}).replace(
        MARK, b"0." + b"9" * (size - 200)
    ),
}
