# Changelog

## 0.1.1 (2026-12-30)

Results that were wrong:

- A `keep` phrase that is broken over two lines in the file was not found, so the rule it should protect could be proposed for removal, without a word. It is found now, and `plan` and `run` stop if a `keep` phrase is in no line that can be removed.
- `about` words were found inside other words. `PR` counted for "print" and "improve", and such lines could be proposed for removal as "no difference". Words are now matched from their start, and up to three letters only as a whole word. If they match no line, `plan` says so.
- `lint` called rules for different languages a contradiction, such as double quotes in Python and single quotes in JavaScript. It now looks at the languages named in the rule or in the headings above it. It also took 1,000 and 1000 for different numbers, and skipped commands after a commit message with a # in it.
- An item indented with a tab after a blank line was cut off from its bullet. A line that starts with code in three backticks took the lines below it into one unit.
- A `run` command that the shell cannot find counted as a failed check. The run now stops and says so.

Also: `--json` can no longer overwrite the saved answers and checks its folder before the first run, the report says when coverage was guessed or when a shorter file is left from an earlier run, and very long lines of dashes or spaces no longer hang the tool.

## 0.1.0 (2026-12-30)

First release: units from Markdown, a search for needed and harmful units that repeats runs until each comparison is settled, a check that the agent reads the file, saved and resumable runs, a shorter file with a diff, `plan`, `lint`, `init` and `simulate`.
