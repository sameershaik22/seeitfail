"""Checking that a spec still fits the code, without running anything."""

from __future__ import annotations

import pathlib

from seeitfail import edit, runners
from seeitfail.spec import Mutation


def problems(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Why [mutation] no longer fits the code under [root]; an empty list when it does.

    Code moves while specs stay put.  An "old" text that no longer matches is
    a check that has quietly stopped existing, and so is an expected test
    that has since been renamed.
    """
    path = root / mutation.file
    if not path.is_file():
        return [f"file not found: {mutation.file}"]
    _, why = edit.mutated(path.read_bytes(), mutation.old, mutation.new, mutation.file)
    if why:
        return [why]
    return (
        runners.dart_stale_names(mutation, root)
        + runners.weak_expects(mutation)
        + runners.timed_expects(mutation)
        + runners.go_stale_names(mutation, root)
        + runners.rspec_stale_names(mutation, root)
        + runners.cargo_stale_names(mutation, root)
        + runners.junit_stale_names(mutation, root)
        + runners.pytest_stale_names(mutation, root)
        + runners.js_stale_names(mutation, root)
        + runners.node_stale_names(mutation, root)
    )
