# deoreo

Finds out which lines of CLAUDE.md, AGENTS.md, a skill or a system prompt matter, by taking parts away and testing.

Instruction files grow, and nobody knows which lines still do something. Studies disagree about their value. One found that context files did not generally improve task success and raised inference cost by over 20% on average, although agents did follow the instructions in them ([arXiv 2602.11988](https://arxiv.org/abs/2602.11988)). Another found lower median runtime and fewer output tokens with an AGENTS.md ([arXiv 2601.20404](https://arxiv.org/abs/2601.20404)). So the useful question is about your file, your checks and your model.

deoreo (덜어, Korean for "taking some away") answers it with as few agent runs as it can. This is from a real run with Claude Haiku on [an invented file](https://github.com/hyeonjoong/deoreo/blob/main/examples/CLAUDE.md), with the list of untested lines cut short:

```text
$ deoreo run
Check             full file  no file  proposed
commit tag        3/3        0/2      7/9       needs the file
price format      3/3        0/2      3/3       needs the file
valid JSON        3/3        3/3      3/3       passes without the file
a list has lines  3/3        3/3      3/3       passes without the file
commit tag passed less often with the proposed file (7/9) than with the full one (3/3). These are too few runs to tell a small drop from chance.

needed (2)
  line 8    Start every commit subject with the shelf tag `CRANE-7:`.
            without it this fails: commit tag
  line 22   Write prices as whole won with the unit in front, like KRW 12000.
            without it this fails: price format

no difference (3)
  line 9    When you are asked for JSON, make sure it is valid JSON.
            its checks pass even with an empty file
  line 11   Keep every answer on a single line, without line breaks.
            its checks pass even with an empty file
  line 23   Every price is written with KRW in front of the number.
            the checks pass without it

not covered (7)
  line 3    This repository holds the web shop of a small store that sells fold...
            no check is about it

"No difference" is about these 4 checks and this agent command only, and a small loss would not show.
```

[한국어 안내](https://github.com/hyeonjoong/deoreo/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/deoreo/blob/main/docs/planning.ko.md)

## Start

```bash
pip install git+https://github.com/hyeonjoong/deoreo
```

Look at the file without running anything:

```bash
deoreo lint CLAUDE.md
```

It lists near duplicates, rules that contradict each other, paths and commands that do not exist, vague lines, and size by section. To test the lines, write a settings file and put your checks in it:

```bash
deoreo init CLAUDE.md
```

```toml
[[check]]
name = "commit tag"
prompt = "Write a one-line commit message for: fixed a typo on the contact page. Answer with the message only."
expect = "^CRANE-7:"
about = ["commit subject"]
```

A check is a prompt plus `expect` (a regular expression the answer must match), `reject` (one it must not match) or `run` (a command that gets the answer on standard input and passes with exit code 0). Patterns ignore case, and `^` and `$` match at every line. Write `(?-i:...)` where case matters. `run` starts in the agent's folder, so give the full path of your own script. `about` holds words that stand in the lines the check is about. Without it deoreo guesses from shared words. See [examples/deoreo.toml](https://github.com/hyeonjoong/deoreo/blob/main/examples/deoreo.toml).

See what it would cost, then run it:

```bash
deoreo plan
```

```bash
deoreo run --max-runs 100
```

`plan` starts no agent. `run` writes `CLAUDE.shorter.md` and a diff next to the original, which it never changes. Every answer is saved in `.deoreo/`, so a stopped run goes on where it was, and changing a pattern costs nothing. An answer is used again while the agent command, the file text, the prompt, the `run` command and the check's folder are the same. If you change a script that the command calls, or the model behind a name changes, delete `.deoreo/` first.

## What the results mean

| result | meaning |
|---|---|
| needed | in the proposed file, a check fails without this unit |
| no difference | a check is about it, and passes without it |
| not covered | no usable check is about it. It stays in the proposed file unless you use `--drop-uncovered` |
| harmful | a check passes without the file and fails while this unit is there |

"No difference" covers only the checks you gave. A rule against deleting data looks useless until a check tempts the agent to delete data. Put words of rules that must stay in `keep`, such as `keep = ["delete customer data"]` at the top of `deoreo.toml`. Words in a heading do not count.

Two lines that say the same each look useless while the other is there. deoreo keeps one of them. If the twin that stays is a line your check was not about, it is listed as needed, and if several twins stay, the report says not to remove them all.

## How it works

1. The file is split into units: a bullet with everything nested in it, a paragraph, a code block with the paragraph above it. Headings stay while something under them stays. `--by section` takes whole sections.
2. A made-up code word is put in the file and asked for. If it does not come back, the agent is not reading the file and the run stops. Otherwise every line would look useless.
3. Each check runs with the full file and with an empty one. If both pass, no line is needed for that check and the search is over.
4. Otherwise a binary search looks for the shortest part of the file that still passes, starting with the lines the check is about. If the check only fails with the file, the same search finds the lines that break it.
5. One run proves little, so each comparison is repeated until a sequential test (Wald) is settled: with the defaults three passes in a row, or two failures in a row, up to 9 runs. An unclear result counts as a failure. In the search for needed lines that keeps lines in.
6. Each needed unit is taken away once more, and all checks run on the proposed file. If one fails, lines are put back until it passes, or no file is written.

The default agent is `claude -p` with Haiku, no tools and no user settings, in an empty folder, with the file added to the system prompt. Change `command` under `[agent]` to use another model or agent. Results are about that command.

## What was tested

The search on a simulated agent, where the truth is known: 24 units and 6 checks (three need one unit, one needs two, one needs none, one is broken by a unit), 200 trials each, no hints about which lines matter. "Checks work" is the share of trials in which the units that were kept really satisfy all six checks.

| pass rate with and without the needed rule | method | exactly the right units | checks work | mean runs |
|---|---|---|---|---|
| 0.97 and 0.05 | deoreo | 98% | 98% | 156 |
| | one at a time | 84% | 100% | 408 |
| | one at a time, empty file first | 88% | 99% | 339 |
| 0.90 and 0.20 | deoreo | 54% | 76% | 240 |
| | one at a time | 1% | 72% | 481 |
| 0.90 and 0.20, with `--error 0.01 --most 20` | deoreo | 95% | 98% | 309 |
| | one at a time | 42% | 90% | 795 |

These commands print the three settings:

```bash
deoreo simulate
```

```bash
deoreo simulate --with-rule 0.9 --without-rule 0.2
```

```bash
deoreo simulate --with-rule 0.9 --without-rule 0.2 --error 0.01 --most 20
```

If your checks waver, use the stricter setting. With the defaults, about one proposal in four was missing something in the second setting. The simulated agent is simpler than a real one: its runs are independent and rules do not weaken each other.

The real run above took 54 short runs and $0.04. Taking the 12 units away one at a time was expected to take 152. It found both needed rules, kept one of two rules that say the same, and saw that the JSON check passes without the JSON rule. Two things did not go as planned. The line "Keep every answer on a single line" was put there to do harm, but Haiku ignored it and wrote the list on seven lines. And the commit tag passed only 7 of 9 times with the proposed file, so a small loss cannot be ruled out. The harmful case is therefore tested only on the simulated agent and a scripted one. After this run the tool was changed to keep the blank line below a removed unit, and the agent was not run again. The report above is printed by the present version from the saved answers of that run.

## Limits

- It tests what your checks test. Good checks are the work.
- Small drops, such as from 95% to 85%, are not detected with so few runs, and larger ones can be missed. The chance that one comparison is called a pass, worked out exactly for the defaults: 96% if the true pass rate is 0.9, 58% at 0.7, 36% at 0.6, 19% at 0.5 and 3% at 0.3. With `--error 0.01 --most 20`: 99%, 60%, 30%, 11% and 1%.
- `--error` is per comparison. A search makes many of them, so the chance of some mistake in a whole run is higher.
- The search assumes that adding lines does not undo a pass. Where rules interfere, the last step notices that the proposed file fails, but may not find the reason.
- If a check fails with and without the file, deoreo cannot say whether one line blocks another.
- A shorter file saves tokens. It may not make the agent more obedient: a study of 1,650 sessions found no detectable effect of file size on adherence ([arXiv 2605.10039](https://arxiv.org/abs/2605.10039)).
- The default command adds the file to the system prompt. That is not the place where Claude Code puts CLAUDE.md, so a line may weigh differently there.
- Token counts are an estimate, one per four bytes.
- `lint` compares words. It misses contradictions in other words and flags some lines that are fine.
- Check commands and the agent command run on your machine with your rights. Read a `deoreo.toml` from someone else before you run it. The agent command is started without a shell. If you start a shell yourself, as in `sh -c`, do not write `{prompt}` inside its text: leave it out and the prompt comes on standard input.

## Related work

[promptmin](https://cdn.jsdelivr.net/npm/promptmin@1.0.2/README.md) shrinks a prompt with delta debugging to the smallest one that still shows a failure. The skills [earn-your-tokens](https://www.claudecodehq.com/playbooks/earn-your-tokens) and [agents-md-evals](https://www.skills.sh/vltansky/skills/agents-md-evals) guide an agent through comparing runs with and without the file, or with whole sets of files. deoreo is a program that gives a result per line, repeats runs until each comparison is settled, and says which lines were not tested.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest -n 3
```

No dependencies. MIT license.
