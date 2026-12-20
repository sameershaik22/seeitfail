"""What each test runner prints when a test fails, and what can be checked without running it.

Telling a test's failure apart from any other failure is the hard part of a
mutation check: a mutation that stops the code compiling fails every test,
and proves nothing about the one that matters.  Each runner reports
failures in its own way, and this module knows the ones named below.  Any
other command still works: it is judged by its exit code and by the texts
its mutation expects.
"""

from __future__ import annotations

import functools
import glob
import os
import pathlib
import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Sequence

from seeitfail.spec import Mutation, split_command

FLUTTER = "flutter test"
DART = "dart test"
PYTEST = "pytest"
UNITTEST = "unittest"
GO = "go test"
NODE = "node --test"
GRADLE = "gradle"
JEST = "jest"
VITEST = "vitest"
CARGO = "cargo test"
RSPEC = "rspec"
MAVEN = "maven"
DOTNET = "dotnet test"
SWIFT = "swift test"
PHPUNIT = "phpunit"

# Where Gradle and Maven write their JUnit XML reports, below the folder they run in.
GRADLE_REPORTS = "**/build/test-results/**/*.xml"
MAVEN_REPORTS = "**/target/surefire-reports/*.xml"
DEFAULT_REPORTS: dict[str, str] = {
    GRADLE: GRADLE_REPORTS,
    MAVEN: MAVEN_REPORTS,
}

# Node's test runner marks a failing test's line with one of these.
FAILURE_MARKERS = ("not ok", "✖")

_SWIFT_XCTEST_FAILURE = re.compile(r"^\s*Test Case '.+' failed \([^)]+\)\.$")
_SWIFT_TESTING_FAILURE = re.compile(r"^\s*✘ Test .+ failed after .+\.$")
_TIMED_EXPECTATIONS = (
    re.compile(r"^--- FAIL: .+ \(\d+(?:\.\d+)?s\)$"),
    re.compile(r"^Failed .+ \[(?:<\s*)?\d+(?:\.\d+)?\s*ms\]$"),
    re.compile(r"^Test Case '.+' failed \(\d+(?:\.\d+)? seconds?\)\.$"),
    re.compile(r"^✘ Test .+ failed after \d+(?:\.\d+)? seconds?\.$"),
)
_PHPUNIT_FAILURE = re.compile(
    r"^\s*\d+\)\s+[\w\\]+::\w+"
    r'(?: with data set (?:#\d+|".*")(?: \(.*\))?|(?:#\d+|@.+) with data \(.*\))?\s*$'
)

# A line that reports a failing test, for each runner.
_FAILURE_LINE: dict[str, Callable[[str], bool]] = {
    FLUTTER: lambda line: "[E]" in line,
    DART: lambda line: "[E]" in line,
    PYTEST: lambda line: line.startswith(("FAILED ", "ERROR ")),
    UNITTEST: lambda line: (
        line.startswith(("FAIL: ", "ERROR: ")) and "(unittest.loader._FailedTest" not in line
    ),
    GO: lambda line: line.lstrip().startswith("--- FAIL:"),
    NODE: lambda line: line.lstrip().startswith(("not ok ", "✖ ")),
    JEST: lambda line: line.lstrip().startswith("● ") and "Test suite failed to run" not in line,
    VITEST: lambda line: line.lstrip().startswith("FAIL ") and " > " in line,
    CARGO: lambda line: line.lstrip().startswith("test ") and line.rstrip().endswith(" ... FAILED"),
    RSPEC: lambda line: line.lstrip().startswith("rspec ") and " # " in line,
    DOTNET: lambda line: re.match(r"^\s*Failed .+ \[[^\]]+\]$", line) is not None,
    SWIFT: lambda line: (
        _SWIFT_XCTEST_FAILURE.match(line) is not None
        or _SWIFT_TESTING_FAILURE.match(line) is not None
    ),
    PHPUNIT: lambda line: _PHPUNIT_FAILURE.match(line) is not None,
}

# What a runner prints when the code did not compile, so that no test ran.
_COMPILE_ERROR = {
    GRADLE: re.compile(r"> Task \S*:compile\S* FAILED|Execution failed for task '\S*:compile\S*'"),
    GO: re.compile(r"\[(?:build|setup) failed\]"),
    PYTEST: re.compile(r"ERROR collecting "),
    UNITTEST: re.compile(r"^ImportError: Failed to import test module:", re.MULTILINE),
    JEST: re.compile(r"Test suite failed to run"),
    VITEST: re.compile(
        r"Transform failed with|Failed to parse source|\bSyntaxError:|Parse failure"
    ),
    CARGO: re.compile(r"error: could not compile"),
    RSPEC: re.compile(r"An error occurred while loading"),
    MAVEN: re.compile(r"COMPILATION ERROR"),
    DOTNET: re.compile(r"\berror CS\d+:"),
    SWIFT: re.compile(r"error: (?:emit-module command failed|compile command failed)"),
    PHPUNIT: re.compile(r"(?m)^\s*(?:ParseError|Fatal error):"),
}


# The runners that keep nothing built from the code between runs.  Started
# directly, such a command is proved restored by the file reading back byte
# for byte.  A launcher in front (uv run, npm run, make) may build on the
# way, and RSpec's usual loader, bootsnap, caches compiled code by the
# file's size and its time to the second, so those run again.
_NOTHING_KEPT = frozenset({PYTEST, GO, NODE, JEST, VITEST})
# Launchers that start a package's own program, never one of its scripts.
_LAUNCHERS = frozenset({"npx", "pnpx", "bunx"})
_PYTHON = re.compile(r"(?:python|pypy)[\d.]*|py")


def restore_run_needed(cmd: str | Sequence[str]) -> bool:
    """Whether [cmd] must run once more on the restored code to prove the restore.

    Only a runner that keeps nothing built from the code, started directly,
    is proved restored by the file reading back byte for byte: ``pytest`` or
    ``python -m pytest``, ``go test``, ``node --test``, and ``jest`` or
    ``vitest``, by name or through ``npx``.  Anything else, a shell command,
    a launcher that may build first, a runner that builds or a command this
    module does not know, may still hold a build of the broken code, so it
    runs again.
    """
    runner = kind(cmd)
    if isinstance(cmd, str) or runner not in _NOTHING_KEPT:
        return True
    found = [_program(word) for word in cmd]
    if runner == PYTEST:
        if _PYTHON.fullmatch(found[0]) and found[1:2] == ["-m"]:
            found = found[2:]
        return found[:1] not in (["pytest"], ["py.test"])
    if runner == GO:
        return found[:2] != ["go", "test"]
    if runner == NODE:
        options = found[1 : found.index("--test")]
        return found[0] != "node" or not all(word.startswith("-") for word in options)
    if found[0] in _LAUNCHERS:
        found = found[1:]
    return found[:1] != [runner]


def words(cmd: str | Sequence[str]) -> list[str]:
    """A command's words, for reading it; for ``sh -c "..."``, the words of its script.

    The words are only read, never run, so a quote that is never closed is
    read as part of a word.
    """
    if isinstance(cmd, str):
        try:
            parts = split_command(cmd)
        except ValueError:
            parts = cmd.split()
    else:
        parts = list(cmd)
    if len(parts) > 2 and _program(parts[0]) in ("sh", "bash") and parts[1] == "-c":
        return words(parts[2])
    return parts


def kind(cmd: str | Sequence[str]) -> str:
    """The test runner that [cmd] runs, or an empty string for one this module does not know."""
    found = words(cmd)
    programs = {_program(word) for word in found}
    if "test" in programs and "flutter" in programs:
        return FLUTTER
    if "test" in programs and "dart" in programs:
        return DART
    if found and _PYTHON.fullmatch(_program(found[0])) and found[1:3] == ["-m", "unittest"]:
        return UNITTEST
    if "pytest" in programs:
        return PYTEST
    if "test" in programs and "go" in programs:
        return GO
    if "node" in programs and "--test" in found:
        return NODE
    if programs & {"gradlew", "gradle"}:
        return GRADLE
    if "jest" in programs:
        return JEST
    if "vitest" in programs:
        return VITEST
    if "test" in programs and "cargo" in programs:
        return CARGO
    if "test" in programs and "dotnet" in programs:
        return DOTNET
    if "test" in programs and "swift" in programs:
        return SWIFT
    if "rspec" in programs:
        return RSPEC
    if programs & {"mvn", "mvnw"}:
        return MAVEN
    if "phpunit" in programs:
        return PHPUNIT
    return ""


def failing_tests(runner: str, output: str) -> list[str]:
    """The lines of [output] that report a failing test.

    For a command this module does not know, any line that any known runner
    would print for a failure.
    """
    checks = [_FAILURE_LINE[runner]] if runner in _FAILURE_LINE else list(_FAILURE_LINE.values())
    return [line.strip() for line in output.splitlines() if any(check(line) for check in checks)]


def junit_failures(pattern: str, base: pathlib.Path, since: float) -> list[str] | None:
    """The failing tests in the JUnit XML reports below [base] written since [since].

    None when no report was written at all, which means the run failed
    before any test ran.
    """
    reports = [
        base / name
        for name in glob.glob(pattern, root_dir=base, recursive=True)
        if os.path.getmtime(base / name) >= since
    ]
    if not reports:
        return None
    failures: list[str] = []
    for report in reports:
        try:
            tree = ElementTree.parse(report)
        except (ElementTree.ParseError, OSError):
            # A report cut short, by a crash for instance, cannot be read;
            # the other reports still count.
            continue
        for case in tree.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                failures.append(case.get("name") or "(a test with no name)")
    return failures


def compile_error(runner: str, output: str) -> bool:
    """Whether [output] says the code did not compile, so that no test ran."""
    pattern = _COMPILE_ERROR.get(runner)
    return bool(pattern and pattern.search(output))


def missing_expectations(expect: Sequence[str], output: str) -> list[str]:
    """The expected texts that [output] does not show.

    Each text must appear somewhere in the output.  When a failure marker
    (``not ok`` or ``✖``) is listed as well, the other texts must appear on
    a line that carries the marker: Node's test runner prints the name of
    every test it runs, passed or failed, so a name alone shows only that
    the test ran.
    """
    markers = [text for text in expect if text in FAILURE_MARKERS]
    if not markers:
        return [text for text in expect if text not in output]
    failing = [line for line in output.splitlines() if any(mark in line for mark in markers)]
    absent = [mark for mark in markers if mark not in output]
    return absent + [
        text
        for text in expect
        if text not in FAILURE_MARKERS and not any(text in line for line in failing)
    ]


# The checks below read test files instead of running them, so that a spec
# which has drifted from the code is found in seconds.


def weak_expects(mutation: Mutation) -> list[str]:
    """Why a flutter or dart test mutation cannot tell its test failing from its test running.

    flutter test prints each test's name as the test starts, and so does dart
    test with its expanded reporter.  Only a name followed by `` [E]`` is
    printed when that test fails and at no other time, by the compact,
    expanded and failures-only reporters.  (The github reporter, their default
    on GitHub's runners, prints no `` [E]`` at all, so a spec names a reporter.)
    """
    if kind(mutation.cmd) not in (FLUTTER, DART):
        return []
    if any(text.endswith(" [E]") for text in mutation.expect):
        return []
    if not mutation.expect:
        return ['"expect" is empty, so any failure at all would count as caught']
    return [
        'no "expect" text ends with " [E]", and a test\'s name alone can be printed '
        "when the test merely starts"
    ]


def timed_expects(mutation: Mutation) -> list[str]:
    """Expected runner failure lines that include a duration that changes between runs."""
    return [
        f'"{text}" includes a test duration; leave the duration out'
        for text in mutation.expect
        if any(pattern.fullmatch(text) for pattern in _TIMED_EXPECTATIONS)
    ]


def dart_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """The ``<name> [E]`` texts a flutter or dart test mutation expects, naming no test it runs."""
    expected = [text[: -len(" [E]")] for text in mutation.expect if text.endswith(" [E]")]
    if not expected or kind(mutation.cmd) not in (FLUTTER, DART):
        return []
    found = words(mutation.cmd)
    cwd = _cwd(mutation, root, found)
    after = found[_index(found, "test") + 1 :]
    targets = [cwd / word for word in after if word.endswith(".dart") or (cwd / word).is_dir()]
    files = [target for target in targets if not target.is_dir()]
    folders = [target for target in targets if target.is_dir()]
    if not targets:
        folders = [cwd / "test"]
    for folder in folders:
        files.extend(sorted(folder.rglob("*_test.dart")))
    declared: set[str] = set()
    for path in files:
        if not path.is_file():
            return [f"no test file {_shown(path, root)}"]
        names = _dart_test_names(path)
        if names is None:
            return []
        declared |= names
    # The runner prints a test's groups before its own name, so a name that
    # still exists ends with a declared one, or is the end of one.
    return [
        f'no test is named "{name}"'
        for name in expected
        if not any(name.endswith(known) or known.endswith(name) for known in declared if known)
    ]


def go_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """What a ``go test`` mutation names that no test in its packages is called.

    A ``-run`` pattern that matches no test runs nothing, and ``go test``
    then answers "ok", so the mutation would read MISSED however its code is
    broken.  An expected ``--- FAIL: <name>`` that no test prints can never
    be met.
    """
    if kind(mutation.cmd) != GO:
        return []
    found = words(mutation.cmd)
    cwd = _cwd(mutation, root, found)
    go = _index(found, "go")
    if found[go + 1 : go + 2] == ["-C"] and len(found) > go + 2:
        cwd = cwd / found[go + 2]
    packages = [word for word in found[_index(found, "test") + 1 :] if word.startswith(".")]
    folders: list[pathlib.Path] = []
    for package in packages or ["./..."]:
        if package.endswith("..."):
            base = cwd / package[: -len("...")]
            folders.extend(path for path in [base, *base.rglob("*")] if path.is_dir())
        else:
            folders.append(cwd / package)
    missing = [_shown(folder, root) for folder in folders if not folder.is_dir()]
    if missing:
        return [f"no package {', '.join(missing)}"]
    declared = {
        name
        for folder in folders
        for path in folder.glob("*_test.go")
        for name in _go_test_names(path)
    }
    run = next((word.split("=", 1)[1] for word in found if word.startswith("-run=")), None)
    if run is None and "-run" in found and found.index("-run") + 1 < len(found):
        run = found[found.index("-run") + 1]
    problems = []
    # Go matches the first part of a pattern against the top-level tests' names.
    if run is not None and not any(re.search(run.split("/")[0], name) for name in declared):
        problems.append(f"-run {run} matches no test, so nothing would run")
    for text in mutation.expect:
        if text.startswith("--- FAIL: "):
            name = text[len("--- FAIL: ") :].split()[0].split("/")[0]
            if name not in declared:
                problems.append(f'no test is named "{name}"')
    return problems


_JUNIT_CLASS = re.compile(r"\bclass\s+(\w+)\b([^{]*)\{")
_JUNIT_TEST = r"@(?:\w+\.)*Test\b"
_JUNIT_METHOD = re.compile(
    _JUNIT_TEST + r"\s*(?:\([^()]*\)\s*)?(?:\w+\s+)*(?:void|fun)\s+(\w+|`[^`\n]+`)\s*\("
)
_JUNIT_NON_CODE = re.compile(
    r'''//[^\n]*|/\*.*?\*/|'(?:\\.|[^'\\\n])'|""".*?"""|"(?:\\.|[^"\\])*"''', re.S
)


def junit_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Gradle and Maven expectations that no local Java or Kotlin test can meet."""
    runner = kind(mutation.cmd)
    if runner not in (GRADLE, MAVEN) or not mutation.expect:
        return []
    found = words(mutation.cmd)
    selected = [word.removeprefix("-Dtest=") for word in found if word.startswith("-Dtest=")]
    if len(selected) > 1 or (selected and not re.fullmatch(r"\w+(?:\.\w+)*", selected[0])):
        return []  # Surefire also accepts patterns, lists and method selectors.

    expected = []
    for text in mutation.expect:
        if runner == GRADLE:
            owner, _, name = text.partition(" > ")
            if not re.fullmatch(r"\w+(?:\.\w+)*", owner):
                continue
        else:
            owner, name = (selected[0] if selected else ""), text
        name = name.removesuffix("()")
        # A bare Maven expect may also be part of an assertion message.
        if runner == MAVEN and " " in name and not text.endswith("()"):
            continue
        if re.fullmatch(r"[^\W\d]\w*(?: \w+)*", name):
            expected.append((owner.rsplit(".", 1)[-1], name))
    if not expected:
        return []

    declared: dict[str, set[str]] = {}
    uncertain: set[str] = set()
    try:
        cwd = _cwd(mutation, root, found).resolve()
        if not cwd.is_relative_to(root.resolve()):
            return []
        # Android keeps Kotlin tests under src/test/java, so both kinds are read in either folder.
        for pattern in ("src/test/**/*.java", "src/test/**/*.kt"):
            for path in cwd.rglob(pattern):
                if not path.resolve().is_relative_to(cwd):
                    return []
                stat = path.stat()
                classes, names = _junit_names(path, stat.st_mtime_ns, stat.st_size)
                if names is None:
                    uncertain.update(classes)
                else:
                    declared.setdefault(classes[0], set()).update(names)
        # Tests in another language are not read, so a name without its class may be one of theirs.
        others = any(
            next(cwd.rglob(pattern), None)
            for pattern in ("src/test/**/*.groovy", "src/test/**/*.scala")
        )
    except (OSError, UnicodeError, RuntimeError):
        return []
    if not declared:
        return []
    problems = []
    for owner, name in expected:
        if owner in uncertain or (not owner and (uncertain or others)):
            continue
        if owner and owner not in declared:
            # Not in the Java or Kotlin tests read here: it may be an instrumented or Groovy test.
            continue
        known = [declared.get(owner, set())] if owner else declared.values()
        if not any(name in names for names in known):
            where = f" in {owner}" if owner else ""
            problems.append(f'no test is named "{name}"{where}')
    return problems


@functools.cache
def _junit_names(
    path: pathlib.Path, _mtime: int, _size: int
) -> tuple[list[str], frozenset[str] | None]:
    """None means the runner may know a name the source alone cannot tell us."""
    source = _JUNIT_NON_CODE.sub(" ", path.read_text(encoding="utf-8"))
    classes = _JUNIT_CLASS.findall(source)
    owners = [owner for owner, _ in classes]
    if len(classes) != 1 or re.search(r"\b(?:extends|implements)\b|:", classes[0][1]):
        return owners, None
    if re.search(r"@(?:\w+\.)*(?:\w+Test|TestFactory|TestTemplate|DisplayName\w*)\b", source):
        return owners, None
    if re.search(r"\bimport\s+\S+\.Test\s+as\b", source):
        return owners, None
    matches = _JUNIT_METHOD.findall(source)
    if len(matches) != len(re.findall(_JUNIT_TEST, source)):
        return owners, None
    return owners, frozenset(name.strip("`") for name in matches)


_CARGO_FAILED_TEST = re.compile(r"^test (?P<path>\S+) \.\.\. FAILED$")
_RUST_TEST = re.compile(
    r"^\s*#\[\s*test\s*\]\s*(?:#\[[^\]]*\]\s*)*"
    r"(?:pub(?:\([^)]*\))?\s+)?fn\s+(?P<name>\w+)\b",
    re.M,
)


def cargo_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Each failed test a ``cargo test`` mutation expects that no ``#[test]`` names."""
    if kind(mutation.cmd) != CARGO:
        return []
    expected = [
        match["path"].rsplit("::", 1)[-1]
        for text in mutation.expect
        if (match := _CARGO_FAILED_TEST.fullmatch(text.strip()))
    ]
    if not expected:
        return []

    found = words(mutation.cmd)
    crate = _cwd(mutation, root, found)
    for index, word in enumerate(found):
        if word == "--manifest-path" and index + 1 < len(found):
            manifest = pathlib.Path(found[index + 1])
            crate = manifest.parent if manifest.name == "Cargo.toml" else manifest
            if not manifest.is_absolute():
                crate = _cwd(mutation, root, found) / crate
            break
        if word.startswith("--manifest-path="):
            manifest = pathlib.Path(word.split("=", 1)[1])
            crate = manifest.parent if manifest.name == "Cargo.toml" else manifest
            if not manifest.is_absolute():
                crate = _cwd(mutation, root, found) / crate
            break

    declared = {
        name
        for folder in (crate / "src", crate / "tests")
        if folder.is_dir()
        for path in folder.rglob("*.rs")
        for name in _rust_test_names(path)
    }
    return [f'no test is named "{name}"' for name in expected if name not in declared]


def _rust_test_names(path: pathlib.Path) -> frozenset[str]:
    stat = path.stat()
    return _read_rust_test_names(path, stat.st_mtime_ns, stat.st_size)


@functools.cache
def _read_rust_test_names(path: pathlib.Path, _mtime: int, _size: int) -> frozenset[str]:
    return frozenset(_RUST_TEST.findall(path.read_text(encoding="utf-8", errors="replace")))


def pytest_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Each ``FAILED <file>::<test>`` a pytest mutation expects whose file or test is gone."""
    if kind(mutation.cmd) != PYTEST:
        return []
    cwd = root / mutation.cwd
    problems = []
    for text in mutation.expect:
        match = _PYTEST_ID.match(text)
        if not match:
            continue
        relative = match["file"]
        path = next((base / relative for base in (cwd, root) if (base / relative).is_file()), None)
        if path is None:
            problems.append(f"no test file {relative}")
            continue
        for name in filter(None, match["rest"].split("::")):
            found, has_bases = _pytest_definition(path, name)
            if not found:
                problems.append(f'no test or class is named "{name}" in {relative}')
                break
            if has_bases:
                # A class with base classes may inherit the test that follows.
                break
    return problems


def js_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """The Jest or Vitest failure names that explicit test files no longer declare."""
    runner = kind(mutation.cmd)
    if runner not in (JEST, VITEST):
        return []
    expected = [
        line.lstrip()
        for line in mutation.expect
        if "\n" not in line and line.strip() != "● Console" and _FAILURE_LINE[runner](line)
    ]
    if not expected:
        return []
    cwd, targets = _js_targets(mutation, root, runner)
    if not targets:
        return []
    names = {path: _js_test_names(path) for path in targets}
    if runner == JEST:
        if any(value is None for value in names.values()):
            return []
        headings = [
            "● " + " \u203a ".join(parts) for values in names.values() for parts in values or ()
        ]
        return [
            f'no test is named "{line[2:]}"'
            for line in expected
            if not any(heading.startswith(line) for heading in headings)
        ]
    problems = []
    for line in expected:
        file, _, title = line[5:].lstrip().partition(" > ")
        if not title:
            continue
        for base in (cwd, root):
            key = _local_js_path(base / file.replace("\\", "/"), root)
            if key is None or key not in names:
                continue
            titles = names[key]
            if titles is not None and not any(
                " > ".join(parts).startswith(title) for parts in titles
            ):
                problems.append(f'no test is named "{title}" in {_shown(key, root.resolve())}')
            break
    return problems


def node_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Expected Node test titles no longer declared by explicitly named files."""
    if kind(mutation.cmd) != NODE or not any(
        text.strip() in FAILURE_MARKERS for text in mutation.expect
    ):
        return []
    expected = [
        text.strip()
        for text in mutation.expect
        if text.strip() and text.strip() not in FAILURE_MARKERS and "\n" not in text
    ]
    if not expected:
        return []
    _, targets = _js_targets(mutation, root, NODE)
    if not targets:
        return []
    groups = [_js_test_names(path, node=True) for path in targets]
    if any(group is None for group in groups):
        return []
    # TAP reports suites and their children on separate lines. Expectations
    # are substrings of the output, not necessarily complete names.
    titles = {title for group in groups for parts in group or () for title in parts}
    return [
        f'no test is named "{title}"' for title in expected if not any(title in t for t in titles)
    ]


_JS_FILE = re.compile(r"\.(?:[cm]?[jt]s|[jt]sx)$", re.I)
_JS_SWITCHES = frozenset(
    {
        "--runInBand",
        "-i",
        "--runTestsByPath",
        "--ci",
        "--silent",
        "--no-color",
        "--run",
        "--watch=false",
    }
)
_JS_OPTIONS = frozenset({"--reporter", "--reporters", "--testNamePattern", "-t", "--config", "-c"})
_NODE_OPTIONS = frozenset(
    {
        "--test-reporter",
        "--test-reporter-destination",
        "--test-name-pattern",
        "--test-skip-pattern",
        "--test-concurrency",
        "--test-timeout",
    }
)


def _js_targets(
    mutation: Mutation, root: pathlib.Path, runner: str
) -> tuple[pathlib.Path, list[pathlib.Path]]:
    """Take only explicit source paths of a directly invoked runner, never a broad filter."""
    found = words(mutation.cmd)
    cwd = root / mutation.cwd
    if isinstance(mutation.cmd, str) and found[:1] == ["cd"] and found[2:3] == ["&&"]:
        cwd /= found[1]
        found = found[3:]
    if found and _program(found[0]) in _LAUNCHERS:
        found = found[1:]
        if found[:1] in (["--no-install"], ["--"]):
            found = found[1:]
    if runner == NODE:
        if not found or _program(found[0]) != "node" or found[1:2] != ["--test"]:
            return cwd, []
        args = iter(found[2:])
    else:
        if not found or _program(found[0]) != runner:
            return cwd, []
        args = iter(found[1:])
    files = []
    for word in args:
        if word == "--" or (
            runner != NODE and (word in _JS_SWITCHES or (word == "run" and runner == VITEST))
        ):
            continue
        option, equals, value = word.partition("=")
        if option in (_NODE_OPTIONS if runner == NODE else _JS_OPTIONS):
            if not (value if equals else next(args, "")):
                return cwd, []
            continue
        if word.startswith("-") or not _JS_FILE.search(word) or any(c in word for c in "*?[]$"):
            return cwd, []
        path = _local_js_path(cwd / word.replace("\\", "/"), root)
        if path is None:
            return cwd, []
        files.append(path)
    return cwd, list(dict.fromkeys(files))


def _local_js_path(path: pathlib.Path, root: pathlib.Path) -> pathlib.Path | None:
    try:
        path = path.resolve()
        return path if path.is_relative_to(root.resolve()) else None
    except (OSError, RuntimeError, ValueError):
        return None


# Read just the tokens that distinguish test declarations from comments and
# quoted data, and keep parentheses to recover nested describe calls.
_JS_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*.*?\*/|'(?:[^'\\\r\n]|\\.)*'|"(?:[^"\\\r\n]|\\.)*"|"""
    r"""`(?:[^`\\]|\\.)*`|[\w$]+|[^\s]""",
    re.S,
)
_JS_CALLS = frozenset({"describe", "test", "it", "fit", "xit", "fdescribe", "xdescribe", "xtest"})
_JS_MODIFIERS = frozenset({"only", "skip", "todo", "concurrent", "sequential", "fails"})
_JS_TEST_MODULES = frozenset({JEST, VITEST, "@jest/globals"})


def _js_test_names(path: pathlib.Path, *, node: bool = False) -> frozenset[tuple[str, ...]] | None:
    """None if a runtime or unsupported name could have generated the expected title."""
    try:
        stat = path.stat()
        if path.is_file():
            return _read_js_test_names(path, stat.st_mtime_ns, stat.st_size, node)
    except (OSError, UnicodeError):
        pass
    return None


@functools.cache
def _read_js_test_names(
    path: pathlib.Path, _mtime: int, _size: int, node: bool
) -> frozenset[tuple[str, ...]] | None:
    source = path.read_text(encoding="utf-8-sig")
    tokens = [word for word in _JS_TOKEN.findall(source) if not word.startswith(("/*", "//"))]
    if any(
        word in ("/", "'", '"', "`") or (word.startswith("`") and "${" in word) for word in tokens
    ):
        # Slash can start a regexp; interpolation can contain anything. Don't
        # mistake those for calls or take punctuation in them as syntax.
        return None
    names = set()
    suites: list[tuple[int, str]] = []
    depth = 0
    node_module = ("'node:test'", '"node:test"')
    modules = _JS_TEST_MODULES | {"node:test"} if node else _JS_TEST_MODULES
    for i, word in enumerate(tokens):
        if node:
            if word == "test" and tokens[max(0, i - 1) : i] == ["."]:
                # Context subtests may have runtime titles.
                return None
            if word in node_module and tokens[max(0, i - 1) : i] == ["from"]:
                last_import = next((j for j in range(i - 2, -1, -1) if tokens[j] == "import"), i)
                if tokens[last_import + 1 : last_import + 2] not in (["{"], ["*"], ["test"]):
                    return None
            if (
                word == "test"
                and tokens[i + 1 : i + 4] == ["=", "require", "("]
                and any(part in node_module for part in tokens[i + 4 : i + 5])
            ):
                continue
        if (
            word == "*"
            and tokens[i + 1 : i + 2] == ["as"]
            and tokens[i + 3 : i + 4] == ["from"]
            and any(name.strip("'\"") in modules for name in tokens[i + 4 : i + 5])
        ) or (
            word in ("require", "import")
            and tokens[i + 1 : i + 2] == ["("]
            and any(name.strip("'\"") in modules for name in tokens[i + 2 : i + 3])
            and tokens[max(0, i - 2) : i] != ["}", "="]
            and not (
                node
                and tokens[max(0, i - 2) : i] == ["test", "="]
                and any(part in node_module for part in tokens[i + 2 : i + 3])
            )
        ):
            # Namespaced or aliased tests could carry a title we can't see.
            return None
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
            if depth < 0:
                return None
            while suites and suites[-1][0] > depth:
                suites.pop()
        elif word in _JS_CALLS and (i == 0 or tokens[i - 1] != "."):
            j = i + 1
            while tokens[j : j + 1] == ["."] and tokens[j + 1 : j + 2]:
                if tokens[j + 1] not in _JS_MODIFIERS:
                    return None
                j += 2
            if tokens[j : j + 1] in (["as"], ["="], [":"], ["<"]):
                return None
            if tokens[j : j + 1] != ["("]:
                if i > 0 and tokens[i - 1] == "=":
                    return None
                continue
            if i > 0 and tokens[i - 1] == "function":
                return None
            title, end = [*tokens[j + 1 : j + 3], "", ""][:2]
            if not title.startswith(("'", '"')) or end not in (",", ")"):
                return None
            title = title[1:-1]
            if any(ch not in ("'", '"', "\\") for ch in re.findall(r"\\(.)", title, re.S)):
                return None
            title = re.sub(r"\\(.)", r"\1", title)
            if word.endswith("describe"):
                if tokens[j + 3 : j + 4] not in (["("], ["function"], ["async"]):
                    return None
                if node:
                    names.add((*[name for _, name in suites], title))
                suites.append((depth + 1, title))
            else:
                names.add((*[name for _, name in suites], title))
    return frozenset(names) if depth == 0 else None


_GO_TEST = re.compile(r"^func (Test\w*)\(", re.M)

_PYTEST_ID = re.compile(
    r"^(?:FAILED|ERROR) (?P<file>(?:[A-Za-z]:)?[^:]*?\.py)(?=::|\s|$)(?P<rest>(?:::[^\s\[]+)*)"
)
_PYTEST_DEFINITION = (
    r"^[ \t]*(?:(?:async[ \t]+)?def[ \t]+{name}\b"
    r"|class[ \t]+{name}[ \t]*(?P<bases>\([^)]*\w[^)]*\))?"
    r"|{name}[ \t]*=)"
)

# A Dart string literal, and the name a test file gives a test: the first
# argument of test(, testWidgets(, blocTest<...>( or testGoldens(, with
# adjacent literals joined.
_DART_LITERAL = r"""(?:r?'(?:[^'\\\n]|\\.)*'|r?"(?:[^"\\\n]|\\.)*")"""
_DART_TEST = re.compile(
    r"(?<![\w$.])(?:test|testWidgets|blocTest|testGoldens)\s*(?:<[^()]*?>)?\s*\(\s*"
    rf"({_DART_LITERAL}(?:\s*{_DART_LITERAL})*)?"
)


def _go_test_names(path: pathlib.Path) -> frozenset[str]:
    """The top-level tests a Go test file declares, each version of the file read once."""
    stat = path.stat()
    return _read_go_test_names(path, stat.st_mtime_ns, stat.st_size)


@functools.cache
def _read_go_test_names(path: pathlib.Path, _mtime: int, _size: int) -> frozenset[str]:
    return frozenset(_GO_TEST.findall(path.read_text(encoding="utf-8", errors="replace")))


def _pytest_definition(path: pathlib.Path, name: str) -> tuple[bool, bool]:
    """Whether a pytest file defines [name], and whether it is a class with base classes.

    Many mutations expect tests from the same few files, so each version of a
    file is read once and each name looked up in it once.
    """
    stat = path.stat()
    return _find_pytest_definition(path, stat.st_mtime_ns, stat.st_size, name)


@functools.cache
def _find_pytest_definition(
    path: pathlib.Path, mtime: int, size: int, name: str
) -> tuple[bool, bool]:
    match = re.search(
        _PYTEST_DEFINITION.format(name=re.escape(name)), _pytest_source(path, mtime, size), re.M
    )
    return match is not None, bool(match and match["bases"])


@functools.cache
def _pytest_source(path: pathlib.Path, _mtime: int, _size: int) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _dart_test_names(path: pathlib.Path) -> frozenset[str] | None:
    """The names a Dart test library gives its tests, its ``part`` files included.

    None when a name is built at run time, as in ``test(c['name'], ...)`` or
    ``'$x'``: a name missing from the others then proves nothing.  Each version
    of a file is read once, because many mutations share a few test files.
    """
    stat = path.stat()
    return _read_dart_test_names(path, stat.st_mtime_ns, stat.st_size)


@functools.cache
def _read_dart_test_names(path: pathlib.Path, _mtime: int, _size: int) -> frozenset[str] | None:
    source = path.read_text(encoding="utf-8", errors="replace")
    for part in re.findall(r"^part\s+'([^']+)';", source, re.M):
        part_path = path.parent / part
        if part_path.is_file():
            source += "\n" + part_path.read_text(encoding="utf-8", errors="replace")
    names: set[str] = set()
    for match in _DART_TEST.finditer(source):
        if match.group(1) is None:
            return None
        name = ""
        for piece in re.findall(_DART_LITERAL, match.group(1)):
            if piece.startswith("r"):
                name += piece[2:-1]
                continue
            body = piece[1:-1]
            if re.search(r"(?<!\\)\$", body):
                return None
            name += re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), body)
        names.add(name)
    return frozenset(names)


def _program(word: str) -> str:
    """The program a command word names: its file name, lower case, without .exe, .bat or .cmd."""
    name = os.path.basename(word.replace("\\", "/")).lower()
    for suffix in (".exe", ".bat", ".cmd"):
        name = name.removesuffix(suffix)
    return name


def _index(found: list[str], program: str) -> int:
    """Where [program] is among the words, or -1 when it is not there."""
    return next((i for i, word in enumerate(found) if _program(word) == program), -1)


def _cwd(mutation: Mutation, root: pathlib.Path, found: list[str]) -> pathlib.Path:
    """The folder a command's test paths are relative to, following a leading ``cd``."""
    cwd = root / mutation.cwd
    if "cd" in found and found.index("cd") + 1 < len(found):
        cwd = cwd / found[found.index("cd") + 1]
    return cwd


def _shown(path: pathlib.Path, root: pathlib.Path) -> str:
    """[path] relative to [root] when it is below it, for messages."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


_RSPEC_HELPER = re.compile(r"(?:let!?\(:\w+\)|subject(?:\(:\w+\))?)\s*\{([^{}]+)\}")
_RSPEC_HOOK = re.compile(
    r"(?:before|after|around)(?:\(:(?:each|all|example|context)\))?\s+do(?:\s+\|\w+\|)?"
)


def _rspec_setup_expression(text: str) -> bool:
    """Only accept simple, self-contained lines that cannot change the block nesting."""
    code = re.sub(r"""(?:'[^'\\]*'|"[^"\\#]*")""", "value", text.strip())
    if not re.fullmatch(r"[\w.:!?@, =()]+", code) or code.endswith((".", ",", "=")):
        return False
    if re.search(r"\b(?:do|end|if|unless|while|until|for|begin|case|class|module|def)\b", code):
        return False
    if re.search(r"\b(?:it|example|specify|describe|context)\b(?!\.)", code):
        return False
    depth = 0
    for char in code:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _rspec_examples(path: pathlib.Path) -> dict[str, list[int]] | None:
    """Index simple quoted blocks. An uncertain nesting invalidates the whole file."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    stack: list[str | None] = []
    in_hook = False
    examples: dict[str, list[int]] = {}
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"end(?:\s*#.*)?", line):
            if in_hook:
                in_hook = False
                continue
            if not stack:
                return None
            stack.pop()
            continue
        if in_hook:
            if not _rspec_setup_expression(line):
                return None
            continue
        if stack and None not in stack:
            helper = _RSPEC_HELPER.fullmatch(line)
            if helper and _rspec_setup_expression(helper[1]):
                continue
            if _RSPEC_HOOK.fullmatch(line):
                in_hook = True
                continue
        block = re.fullmatch(
            r"""(?:RSpec\.)?(describe|context|it|specify|example)\s+(["'])(.+?)\2\s+do""",
            line,
        )
        if block:
            kind_, quote, name = block.groups()
            if "#{" in name or "\\" in name or quote in name:
                return None
            if kind_ in ("describe", "context"):
                stack.append(name)
            else:
                full = " ".join([s for s in stack if s is not None] + [name])
                examples.setdefault(full, []).append(number)
                stack.append(None)
        elif None not in stack and not line.startswith(("require ", "require_relative ")):
            return None
    return None if stack else examples


def rspec_stale_names(mutation: Mutation, root: pathlib.Path) -> list[str]:
    """Check the file, line and full example name printed by RSpec."""
    if kind(mutation.cmd) != RSPEC:
        return []
    cwd = _cwd(mutation, root, words(mutation.cmd))
    problems = []
    for text in mutation.expect:
        match = re.fullmatch(r"rspec \./(.+\.rb):([0-9]+) # (.+)", text)
        if not match:
            continue
        filename, line, description = match.groups()
        path = (cwd / filename).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            continue
        examples = _rspec_examples(path)
        if examples is None:
            continue
        locations = examples.get(description, [])
        if not locations:
            problems.append(f'no example is named "{description}" in {filename}')
        elif int(line) not in locations:
            problems.append(f'"{description}" now starts on line {locations[0]} of {filename}')
    return problems
