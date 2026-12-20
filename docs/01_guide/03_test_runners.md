# Test runners

seeitfail runs any command, and judges it by its exit code and the `expect`
texts. For the runners below it knows more: which lines of output name a
failing test, what a compile error looks like, and how to check, without
running anything, that the tests a spec expects still exist.

seeitfail recognises the runner from the command, so `pytest`,
`python -m pytest` and a path to `pytest.exe` are all pytest. Each example
below shows a mutation's `cmd` and `expect` lines. An `expect` text must
appear in the output exactly as written, so leave out anything that changes
from run to run, such as a test's duration.

`check` also flags common failure-line formats when an expected text includes
a measured duration. Keep the stable test name and leave the duration out.

## pytest

```text
cmd: pytest tests/test_refunds.py
expect: FAILED tests/test_refunds.py::test_refund_needs_approval
```

- pytest prints `FAILED <file>::<test>` in its summary for each failing test.
  Use that line, without the message after it, as the `expect` text.
- A file that fails to import (`ERROR collecting`) is reported as a compile
  error, not a failing test.
- `check` makes sure the expected file exists, and that it still defines each
  test and class named. A class with base classes may inherit its tests, so
  names after it are not checked.

## python -m unittest

```text
cmd: python -m unittest tests.test_refunds
expect: FAIL: test_needs_approval
```

- Use `FAIL: <test method>` for an assertion failure, or `ERROR: <test method>`
  for an unexpected exception in a test. The summary (`FAILED (failures=1)`)
  is not a test name.
- When unittest cannot import a test module, seeitfail treats it as a compile
  error rather than crediting the loader's placeholder as a test failure.

## flutter test and dart test

```text
cmd: flutter test -r expanded test/refund_test.dart
expect: a refund needs approval [E]
```

- Name a reporter in the command, as `-r expanded` does here. Without one,
  flutter test and dart test choose for you, by where they run: on GitHub's
  runners they choose their github reporter, which prints
  `❌ a refund needs approval (failed)` and never ` [E]`. A spec that works
  on your machine would then fail in CI with WRONG REASON.
- flutter test prints every test's name when the test starts, and so does
  dart test with `-r expanded`, so a name alone may show only that the test
  ran. Add ` [E]` after the name: the compact, expanded and failures-only
  reporters print that line only when the test fails.
- A test's groups are printed before its name. The end of the name is
  enough, such as `needs approval [E]`.
- With colour on (`--color`), dart test puts colour codes between a name and
  its ` [E]`. seeitfail removes colour codes from every command's output
  before it looks for the expected text, so the same spec matches either way.
- `check` reports a mutation with no `[E]` text as weak. It also reads the
  test files the command runs, `part` files included, and reports an expected
  name that no test has. It cannot check names built while the tests run,
  such as `test(case.name, ...)`, so a file with one of those is skipped.

## go test

```text
cmd: go test -run ^TestRefundNeedsApproval$ ./billing/
expect: --- FAIL: TestRefundNeedsApproval
```

- go test prints `--- FAIL: <test>` for each failing test.
- A package that does not build (`[build failed]`) is reported as a compile
  error, not a failing test.
- `check` makes sure each expected test exists in the packages the command
  runs, and that a `-run` pattern matches at least one test. A pattern that
  matches nothing runs nothing, and go test then reports `ok`.

## node --test

```text
cmd: node --test --test-reporter=tap test/refunds.test.js
expect: not ok
expect: a refund needs approval
```

- Node prints every test's name, passed or failed. List the failure marker
  (`not ok`, or `✖` from the spec reporter) together with the name. seeitfail
  then requires both on the same line, which only a failing test prints.
- `--test-reporter=tap` fixes the format. Without it, Node picks a reporter
  for you, and the marker it prints can differ.
- When the command names its test files, `check` reads the expected titles
  from them without running Node. It skips dynamic titles, and commands
  whose test files it cannot tell.

## Gradle, and JUnit XML reports

```text
cmd: ./gradlew test --tests RefundTest
expect: RefundTest > needsApproval
```

- Gradle prints a line for each failing test, `<class> > <test> FAILED`, and
  nothing for tests that pass, so the class and test name are enough.
- `check` looks for an `@Test` method in the named class, in the Java and
  Kotlin files under `src/test`, including in subprojects. It reads
  `needsApproval` and `needsApproval()` alike, and recognises Kotlin names
  in backquotes. It skips names it cannot tell from the source, such as
  inherited tests and custom display names, and a class it finds in none of
  those files, such as an instrumented or a Groovy test.
- seeitfail reads the failing tests from the JUnit XML reports that Gradle
  writes below `build/test-results`. Only reports written during the run
  count.
- If Gradle fails without writing a report, it failed before any test ran,
  and the mutation reads SKIP.
- A failed compile task is reported as a compile error, not a failing test.
- Any other runner that writes JUnit XML works the same way: set `junit` to
  where its reports go, such as `junit: reports/*.xml` for
  `pytest --junitxml=reports/junit.xml`.

## Jest

```text
cmd: npx jest tests/refund.test.js
expect: ● refund › needs approval
```

- Jest prints `● <suite> › <test>` for each failing test.
- `seeitfail check` reads explicitly named local test files and checks the
  expected names without running Jest. It understands plain quoted
  `describe`, `test`, and `it` titles, including nested suites. This is a
  best-effort scan, not a JavaScript parser. It skips files or titles it
  cannot resolve, such as JSX with closing tags, namespaced calls, templates
  and `test.each`.
- A test file that fails to load (`● Test suite failed to run`) is reported
  as a compile error, not a failing test.

## Vitest

```text
cmd: npx vitest run refunds.spec.mjs
expect: FAIL  refunds.spec.mjs > refund > needs approval
```

- Vitest prints `FAIL  <file> > <test>` for each failing test, naming both.
- `seeitfail check` checks plain quoted names just as it does for Jest, but
  checks each expected name in the test file that the failure line names.
- A test file that cannot be parsed or loaded (`SyntaxError:`,
  `Transform failed with`, `Parse failure`) is reported as a compile error, not
  a failing test.

## cargo test

```text
cmd: cargo test refund_needs_approval
expect: test tests::refund_needs_approval ... FAILED
```

- `cargo test` prints `test <path> ... FAILED` for each failing test.
- A crate that does not compile (`error: could not compile`) is reported as a
  compile error, not a failing test.
- `check` reads the crate's `src/` and `tests/` to verify that each expected
  failed test still has a function marked `#[test]`.

## RSpec

```text
cmd: bundle exec rspec spec/refund_spec.rb
expect: rspec ./spec/refund_spec.rb:4 # refund needs approval
```

- RSpec prints `rspec ./<file>:<line> # <description>` under `Failed examples:`
  for each failing example.
- A spec file that fails to load (`An error occurred while loading`) is
  reported as a compile error, not a failing example.
- `check` follows quoted `describe`, `context`, `it`, `specify` and `example`
  blocks to make sure the expected example still exists and starts on that line.
  Groups can include one-line helpers like `let(:refund) { Refund.new }`,
  `let!` and `subject`, and simple `before`, `after` and `around` blocks.
  If a hook contains another block or the file uses syntax `check` cannot
  follow, it skips the whole file.

## Maven

```text
cmd: ./mvnw test -Dtest=RefundTest
expect: needsApproval
```

- `check` looks for the `@Test` method as it does for Gradle. With
  `-Dtest=RefundTest` it looks only in `RefundTest`; without a selector it
  looks in all test classes, unless there are Groovy or Scala tests too. It
  skips patterns and lists of classes.
- seeitfail reads the failing tests from the JUnit XML reports that Surefire
  writes below `target/surefire-reports`, as it does for Gradle, so no `junit`
  pattern is needed. Only reports written during the run count.
- A failed compile (`COMPILATION ERROR`) is reported as a compile error, not a
  failing test.

## dotnet test

```text
cmd: dotnet test
expect: Failed Refunds.Tests.RefundTest.NeedsApproval
```

- `dotnet test` prints `Failed <test name> [<duration>]` for each failing test.
  The summary starts with `Failed!` and is not a test failure line.
- A C# compiler error such as `error CS0029:` is reported as a compile error,
  not a failing test.

## swift test

```text
cmd: swift test
expect: Test Case 'RefundTests.testNeedsApproval' failed
```

- XCTest reports a failing case with `Test Case '<name>' failed (<duration>).`
- Swift Testing reports a failing test with `✘ Test <name> failed after <duration>.`
- When the package cannot be compiled, SwiftPM reports
  `error: emit-module command failed with exit code 1`.

## PHPUnit

```text
cmd: vendor/bin/phpunit tests/RefundTest.php
expect: Tests\RefundTest::testNeedsApproval
```

- PHPUnit prints `<number>) <class>::<method>` for each failing test
  under `There was 1 failure:` or `There were N failures:`.
- For a data provider, the failure line includes the data set number or name,
  such as `with data set #0` or `@large amount with data (100, 200)`.
- seeitfail recognises both `phpunit` and `vendor/bin/phpunit` commands.
- A syntax error (`ParseError:`) or a fatal error (`Fatal error:`) is
  reported as a compile error, not a failing test.
- PHPUnit can also write JUnit XML reports with `--log-junit report.xml`.
  Set `junit: report.xml` to read the failing tests from that report.

## Anything else

Any other command works too, such as `npm test` or a script of
your own. Without knowledge of its output, seeitfail relies on `expect`: give
it a text that only the right failure prints.

Support for another runner is a welcome contribution: see the
[development guide](../12_guidelines/01_development.md).
