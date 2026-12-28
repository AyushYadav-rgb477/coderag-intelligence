"""Deliberate failure for issue 6. The next commit reverts this file."""

import pytest


def test_ci_blocks_merging_when_a_test_fails() -> None:
    pytest.fail("Deliberate failure to verify that CI blocks merging")
