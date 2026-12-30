import json
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from deoreo import cli, config, runner, simulate
from deoreo.lint import lint
from deoreo.search import BROKEN, FAILS, FOLLOWS, NEEDS, UNSTABLE, CheckResult, Result, Rule, minimal, one_at_a_time, search
from deoreo.units import HEADING, Document

DOC = """---
name: x
---
# Title

Intro line one
line two.

## Rules

- First rule
  with more
  - nested

  ```bash
  # not a heading
  ```
- Second rule

Do these:

1. One
2. Two

## Build

Run it:

```sh
make all

- not a bullet
```

## Empty
"""


# Units


def test_units_keep_bullets_code_and_headings_whole():
    d = Document(DOC)
    assert [(u.start, u.label, u.section) for u in d.units] == [
        (6, "Intro line one", "Title"),
        (11, "First rule", "Title > Rules"),
        (18, "Second rule", "Title > Rules"),
        (22, "One", "Title > Rules"),
        (23, "Two", "Title > Rules"),
        (27, "Run it:", "Title > Build"),
    ]
    assert d.units[1].text.endswith("  # not a heading\n  ```")
    assert "- not a bullet" in d.units[5].text


def test_render_drops_headings_and_leads_with_nothing_left():
    d = Document(DOC)
    assert d.render(d.ids) == DOC
    assert d.render([3]) == "---\nname: x\n---\n# Title\n\n## Rules\n\n- Second rule\n"
    assert d.render([5]) == "---\nname: x\n---\n# Title\n\n## Rules\n\nDo these:\n\n2. Two\n"
    assert d.render([]) == "---\nname: x\n---\n"
    assert Document("- a\n- b\n").render([]) == ""
    assert Document("- a\n- b\n\n## H\n\n- c\n").render([1, 3]) == "- a\n\n## H\n\n- c\n"


def test_split_by_section():
    d = Document(DOC, "section")
    assert [u.section for u in d.units] == ["Title", "Title > Rules", "Title > Build"]
    assert d.render([2]).endswith("1. One\n2. Two\n")


@pytest.mark.parametrize("text", ["", "\n\n", "# Only\n", "```\nnever closed\n- x", "- a\n\n\n\n- b", "\n\ntext\n# H", "---\nno end", "* * *\n", "-\n- x\n"])
def test_odd_files_lose_nothing(text):
    d = Document(text)
    assert d.render(d.ids) == text
    assert "".join(text.split()) == "".join("".join("".join(d.lines[b.start : b.end]) for b in d.blocks).split())


def test_tab_indented_items_stay_with_their_bullet():
    assert [u.text for u in Document("- a\n\n\t- b\n- c\n").units] == ["- a\n\n\t- b", "- c"]


def test_backticks_that_close_on_the_same_line_open_no_block():
    assert [u.label for u in Document("```x``` is a word\n\n- a\n- b\n").units] == ["```x``` is a word", "a", "b"]


def test_heading_titles():
    assert [Document(f"{h}\n- a\n").units[0].section for h in ("## C#", "## Rules ##", "# a  b  ", "##")] == ["C#", "Rules", "a  b", ""]
    start = time.perf_counter()
    assert HEADING.match("# " + " " * 20000 + "x" + " " * 20000 + "y")
    assert time.perf_counter() - start < 2


# Search


def test_decision_rule_by_hand():
    # A pass adds ln(0.9/0.3) = 1.10, a fail ln(0.1/0.7) = -1.95, and the limit is ln(19) = 2.94.
    r = Rule()
    assert [r.verdict(2, 0), r.verdict(3, 0)] == [None, "pass"]
    assert [r.verdict(0, 1), r.verdict(0, 2)] == [None, "fail"]
    assert r.verdict(4, 1) is None  # 4.39 - 1.95 = 2.45
    assert r.verdict(5, 1) == "pass"  # 3.55
    assert r.verdict(6, 3) == "unclear"  # 6.59 - 5.84, at the limit of nine
    assert [r.ahead(0, 0), r.ahead(2, 0), r.ahead(1, 0)] == [2, 1, 2]
    with pytest.raises(ValueError):
        Rule(error=0.7)


def steady(needs, bad=None):
    return simulate.World(needs, bad or {}, 1.0, 0.0, random.Random(0))


def test_run_count_by_hand():
    # Full 3 passes, empty 2 fails, prefixes of 4, 6 and 7 fail (2 each), unit 8 alone passes (3).
    ids = list(range(1, 9))
    w = steady({"a": [[8]]})
    r = search(ids, ["a"], w.ask, drop_uncovered=True)
    assert (r.keep, r.needed, r.ok, w.runs) == ([8], {8: ["a"]}, True, 14)
    # One at a time: full 3, seven passes at 3, one fail at 2.
    w = steady({"a": [[8]]})
    assert one_at_a_time(ids, ["a"], w.ask) == {8: ["a"]}
    assert w.runs == 26


def test_right_guess_costs_less():
    w = steady({"a": [[8]]})
    r = search(list(range(1, 9)), ["a"], w.ask, about={"a": [8]}, drop_uncovered=True)
    assert (r.keep, w.runs) == ([8], 8)  # full 3, empty 2, unit 8 alone 3


def test_minimal_finds_every_needed_item():
    for need in ({1}, {5}, {1, 5}, {2, 3, 4}, {1, 2, 3, 4, 5}):
        assert set(minimal([1, 2, 3, 4, 5], lambda kept, need=need: need <= set(kept))) == need


def test_each_state_and_harmful():
    w = steady({"need": [[2]], "free": [], "broken": [], "hopeless": [[99]]}, {"broken": [4]})
    r = search([1, 2, 3, 4], ["need", "free", "broken", "hopeless"], w.ask, drop_uncovered=True, workers=3)
    assert {n: c.state for n, c in r.checks.items()} == {"need": NEEDS, "free": FOLLOWS, "broken": BROKEN, "hopeless": FAILS}
    assert (r.needed, r.harmful, r.keep, r.ok) == ({2: ["need"]}, {4: ["broken"]}, [2], True)
    assert r.checks["need"].final == (3, 3)


def test_uncovered_and_pinned_units_stay():
    w = steady({"a": [[2]]})
    assert search([1, 2, 3, 4], ["a"], w.ask, about={"a": [1, 2]}).keep == [2, 3, 4]
    assert search([1, 2, 3, 4], ["a"], w.ask, about={"a": [1, 2]}, pinned=[1], drop_uncovered=True).keep == [1, 2]


def test_units_of_an_unusable_check_stay():
    w = steady({"a": [[2]], "hopeless": [[99]]})
    assert search([1, 2, 3], ["a", "hopeless"], w.ask, about={"a": [1, 2], "hopeless": [3]}).keep == [2, 3]


def test_one_of_two_twins_is_kept():
    w = steady({"a": [[1, 3]]})
    ids = [1, 2, 3]
    assert len(search(ids, ["a"], w.ask, drop_uncovered=True).keep) == 1
    assert one_at_a_time(ids, ["a"], w.ask) == {}  # the plain way throws both away


def test_a_twin_no_check_is_about_is_named_as_needed():
    # The check is about unit 1 only, but unit 3 does the same and stays, so unit 1 can go and unit 3 cannot.
    w = steady({"a": [[1, 3]]})
    r = search([1, 2, 3, 4], ["a"], w.ask, about={"a": [1]})
    assert (r.keep, r.needed, r.shared, r.ok) == ([2, 3, 4], {3: ["a"]}, {}, True)
    # The same when the twin is kept by the settings.
    r = search([1, 2, 3, 4], ["a"], steady({"a": [[1, 3]]}).ask, about={"a": [1, 2, 3]}, pinned=[3])
    assert (r.keep, r.needed) == ([3, 4], {3: ["a"]})


def test_two_twins_that_both_stay_are_pointed_out():
    d = Document("- a\n- b\n- c\n- d\n")
    r = search(d.ids, ["a"], steady({"a": [[1, 3, 4]]}).ask, about={"a": [1]})
    assert (r.keep, r.needed, len(r.shared)) == ([2, 3, 4], {}, 1)
    unit = next(iter(r.shared))
    assert unit in (3, 4)
    why = {u.id: why for u, _, why in cli.verdicts(d, r, {"a": [1]}, set())}
    assert why[unit] == "no check is about it. Another line that stays does the same for: a. Do not remove both"


def test_a_check_that_fails_with_the_proposed_file_proves_nothing():
    # Unit 2 breaks the check but is kept by the settings, so nothing is known about unit 1.
    d = Document("- a\n- b\n- c\n")
    r = search(d.ids, ["a"], steady({"a": []}, {"a": [2]}).ask, about={"a": [1, 2]}, pinned=[2])
    assert not r.ok
    assert [v for _, v, _ in cli.verdicts(d, r, {"a": [1, 2]}, {2})] == ["not covered", "harmful", "not covered"]


def test_exact_error_rates_in_the_readme():
    def passes(rate, rule, p=0, f=0):
        v = rule.verdict(p, f)
        return float(v == "pass") if v else rate * passes(rate, rule, p + 1, f) + (1 - rate) * passes(rate, rule, p, f + 1)

    assert [round(passes(x, Rule()), 2) for x in (0.9, 0.7, 0.6, 0.5, 0.3)] == [0.96, 0.58, 0.36, 0.19, 0.03]
    assert [round(passes(x, Rule(error=0.01, most=20)), 2) for x in (0.9, 0.7, 0.5, 0.3)] == [0.99, 0.60, 0.11, 0.01]
    with pytest.raises(ValueError, match="Raise --most"):
        Rule(most=2)  # two passes never settle it, so every check would look unstable


def test_needed_by_one_and_harmful_to_another_gives_no_file():
    w = steady({"a": [[2]], "b": []}, {"b": [2]})
    r = search([1, 2, 3], ["a", "b"], w.ask, drop_uncovered=True)
    assert (r.needed, r.harmful, r.keep, r.ok) == ({2: ["a"]}, {2: ["b"]}, [2], False)


def test_wavering_check_is_not_used():
    turns = iter([True, True, False] * 50)  # settles nowhere: 6 of 9
    r = search([1, 2], ["a"], lambda c, k, n: [next(turns) if k else False for _ in range(n)])
    assert (r.checks["a"].state, r.checks["a"].full, r.ok, r.keep) == (UNSTABLE, (6, 9), False, [1, 2])


def test_a_lower_rate_with_the_proposed_file_is_pointed_out(capsys):
    r = Result({"tag": CheckResult("tag", NEEDS, [1], [], (3, 3), (0, 2), (7, 9), True)}, [1], {1: ["tag"]}, {}, True)
    d = Document("- a\n- b\n")
    cli.report(None, d, r, cli.verdicts(d, r, {"tag": [1]}, set()), False)
    assert "tag passed less often with the proposed file (7/9) than with the full one (3/3)." in capsys.readouterr().out


def test_simulation_finds_the_truth_with_fewer_runs():
    rows = {name: (exact, works, runs) for name, exact, works, runs in simulate.table(24, 0.97, 0.05, 100)}
    exact, works, runs = rows["deoreo"]
    assert exact >= 0.93 and works >= 0.95
    assert runs < 0.5 * rows["one at a time, control first"][2]
    assert all(simulate.trial(24, 1.0, 0.0, s)["deoreo"][1:] == (True, True) for s in range(30))


# Lint


def test_lint_findings(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts": {"test": "x"}}', encoding="utf-8")
    (tmp_path / "Makefile").write_text("all: x\n\techo\n", encoding="utf-8")
    text = """# T

- Use tabs for indentation in Go files.
- Never use tabs for indentation in Go files.
- Keep functions under 50 lines each.
- Keep functions under 80 lines each.
- Run the linter before every commit.
- Always run the linter before every commit.
- Look at `src/a.py`, `src/gone.py:12` and [this](gone.md).
- Run `npm run test`, `npm run nope`, `make all` and `make nope`.
- Follow best practices.
- Ask about and/or, `origin/main`, `src/**/*.ts` and `https://x.org/a.md`.

```bash
no-such-program-x --flag
cat <<EOF
not-a-command here
EOF
no-such-program-x again
```
"""
    assert [(n, k, re.sub(r"\s.*", "", m)) for n, k, m in lint(text, tmp_path)] == [
        (4, "contradiction", "line"),
        (6, "contradiction", "line"),
        (8, "duplicate", "line"),
        (9, "dead path", "gone.md"),
        (9, "dead path", "src/gone.py"),
        (10, "dead command", "Makefile"),
        (10, "dead command", "package.json"),
        (11, "vague", '"best'),
        (15, "dead command", "no-such-program-x"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "- The settings tab shows the profile.\n- Remove trailing spaces.\n",
        "- Answer in Korean.\n- Write commit messages in English.\n",
        "- \ub2f5\ubcc0\uc740 \ud55c\uad6d\uc5b4\ub85c \ud55c\ub2e4.\n- \ucee4\ubc0b \uba54\uc2dc\uc9c0\ub294 \uc601\uc5b4\ub85c \uc4f4\ub2e4.\n",
        "- Never edit files in `dist/` or `node_modules/`.\n",
        "- Branch names start with `feature/` or `fix/`.\n",
        "- See [a](docs/a%20b.md) and `src/top.py`.\n",
        '```bash\ngit commit -m "Add x\n\nno-such-word here\n"\n```\n',
        "```console\n$ git status\nno-such-word here\n```\n",
        "```markdown\nSee `docs/x.md`\n```\n",
        "```bash\npushd a\nlocal b\n```\n",
    ],
)
def test_lint_is_quiet_on_ordinary_lines(tmp_path, monkeypatch, text):
    monkeypatch.setattr("shutil.which", lambda name: name if name == "git" else None)
    for name in (".git", ".claude/docs", "src"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / ".claude" / "docs" / "a b.md").write_text("", encoding="utf-8")
    (tmp_path / "src" / "top.py").write_text("", encoding="utf-8")
    assert lint(text, tmp_path / ".claude") == []


def test_lint_still_sees_two_answer_languages(tmp_path):
    assert [k for _, k, _ in lint("- Always answer in Korean.\n- Reply in English.\n", tmp_path)] == ["contradiction"]


@pytest.mark.parametrize(
    "text",
    [
        "- Use double quotes in Python code.\n- Use single quotes in JavaScript code.\n",
        "# My Python app\n\n## Backend (Python)\n\n- Use double quotes.\n\n## JS\n\n### Style\n\n- Use single quotes.\n",
        "- Use tabs for indentation in Go files.\n- Never use tabs for indentation in Python files.\n",
        "- In Python files always indent every block of code with 4 spaces please.\n- In YAML files always indent every block of code with 2 spaces please.\n",
        "- Use tabs in `*.go` files, that is, in Go.\n- Use spaces in `*.py` files.\n",
    ],
)
def test_rules_for_different_languages_do_not_disagree(tmp_path, text):
    assert lint(text, tmp_path) == []


@pytest.mark.parametrize(
    "text, line",
    [
        ("- Use double quotes in JS.\n- Use single quotes in JavaScript.\n", 2),
        ("- Use double quotes.\n- Use single quotes in Python.\n", 2),
        ("- Use double quotes in Python.\n- Use single quotes in Rust.\n- Python strings take single quotes.\n", 3),
        ("## Python\n- Use double quotes.\n- Use single quotes.\n", 3),
        ("- Go to the docs and use tabs.\n- Use spaces in Python.\n", 2),
    ],
)
def test_rules_for_the_same_language_still_disagree(tmp_path, text, line):
    assert [(n, k) for n, k, _ in lint(text, tmp_path)] == [(line, "contradiction")]


def test_lint_reads_thousands_and_a_hash_in_a_message(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: name if name == "git" else None)
    text = "- Lines are at most 1,000 characters long here.\n- Lines are at most 1000 characters long here.\n"
    assert [k for _, k, _ in lint(text, tmp_path)] == ["duplicate"]
    assert [(n, k) for n, k, _ in lint('```bash\ngit commit -m "fix #12"\nno-such-word x\n```\n', tmp_path)] == [(3, "dead command")]
    start = time.perf_counter()
    lint("- a\n" + "-" * 50000 + "\n", tmp_path)
    assert time.perf_counter() - start < 2


def test_lint_command_reports_size(tmp_path, capsys):
    f = tmp_path / "CLAUDE.md"
    f.write_text("# T\n\n## A\n\n- " + "x" * 38 + "\n\n## B\n\n- be careful out there\n", encoding="utf-8")
    assert cli.main(["lint", str(f), "--strict"]) == 1
    out = capsys.readouterr().out
    assert 'CLAUDE.md:9: vague: "be careful" gives' in out
    assert "Size: about 20 tokens" in out  # 79 bytes
    assert re.search(r"10\s+50%\s+A \(1 unit\)", out)


# The whole tool, with a pretend agent

AGENT = """import json, os, sys, uuid
rules = open(sys.argv[1], encoding="utf-8").read()
prompt = sys.stdin.read()
if "code word" in prompt:
    answer = "TAMARIND-4172" if "TAMARIND-4172" in rules else "no idea"
elif "commit" in prompt:
    answer = "docs: typo" if "docs:" in rules else "Fix typo"
elif "days" in prompt:
    answer = "monday, tuesday" if "single line" in rules else "monday\\ntuesday"
else:
    answer = "4"
os.makedirs(LOG, exist_ok=True)
open(os.path.join(LOG, uuid.uuid4().hex), "w").close()  # one file per call: Windows loses concurrent appends
print(json.dumps({"result": answer, "total_cost_usd": 0.01}))
"""
FILE = """# Shop

- Commit subjects start with docs: always.
- Keep each reply on a single line.
- Do sums right.
- Mina folds the \ud559.
"""


@pytest.fixture
def shop(tmp_path):
    (tmp_path / "agent.py").write_text(AGENT.replace("LOG", repr(str(tmp_path / "log"))), encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text(FILE, encoding="utf-8")
    command = json.dumps([sys.executable, str(tmp_path / "agent.py"), "{file}"])
    (tmp_path / "deoreo.toml").write_text(
        f"""file = "CLAUDE.md"
[agent]
command = {command}
[[check]]
name = "commit"
prompt = "Write a commit message"
expect = "^docs:"
about = ["commit"]
[[check]]
name = "days"
prompt = "List two days"
expect = "monday\\ntuesday"
about = ["single line"]
[[check]]
name = "sums"
prompt = "2 + 2"
expect = "^4$"
about = ["sums"]
""",
        encoding="utf-8",
    )
    return tmp_path


def calls(folder):
    return len(list((folder / "log").iterdir())) if (folder / "log").exists() else 0


def test_run_end_to_end(shop, capsys):
    args = ["run", "--config", str(shop / "deoreo.toml"), "--json", str(shop / "out.json"), "--parallel", "3"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    # probe 1; commit 3+2+3, 2 without it, 3 proposed; days 2+3+3 and 3 proposed; sums 3+3 and 3 proposed
    assert calls(shop) == 1 + 13 + 11 + 9
    assert "Runs: 34 new, $0.34, 0 saved from before." in out
    assert re.search(r"commit +3/3 +0/2 +3/3 +needs the file", out)
    assert re.search(r"days +0/2 +3/3 +3/3 +broken by the file", out)
    data = json.loads((shop / "out.json").read_text(encoding="utf-8"))
    assert [(u["line"], u["verdict"], u["kept"]) for u in data["units"]] == [(3, "needed", True), (4, "harmful", False), (5, "no difference", False), (6, "not covered", True)]
    assert (shop / "CLAUDE.shorter.md").read_text(encoding="utf-8") == "# Shop\n\n- Commit subjects start with docs: always.\n- Mina folds the \ud559.\n"
    assert "-- Keep each reply on a single line." in (shop / "CLAUDE.shorter.diff").read_text(encoding="utf-8")
    assert (shop / "CLAUDE.md").read_text(encoding="utf-8") == FILE
    assert "about 18 tokens instead of 32, 44% less" in out  # 73 and 126 bytes
    # The same again is free, and an edited proposal is left alone.
    (shop / "CLAUDE.shorter.md").write_text("mine", encoding="utf-8")
    assert cli.main(args) == 0
    assert "Runs: 0 new, 34 saved from before." in (out := capsys.readouterr().out) and "left alone" in out
    assert calls(shop) == 34 and (shop / "CLAUDE.shorter.md").read_text(encoding="utf-8") == "mine"


def test_stop_and_resume(shop, capsys):
    args = ["run", "--config", str(shop / "deoreo.toml")]
    assert cli.main([*args, "--max-runs", "10"]) == 3
    assert calls(shop) <= 10 and not (shop / "CLAUDE.shorter.md").exists()
    assert cli.main(args) == 0
    assert calls(shop) == 34


def test_every_stop_gives_its_reason(shop, capsys):
    # The first check waits for a free slot when the second one hits the limit. The reason must not get lost.
    for most in (4, 5, 6):
        assert cli.main(["run", "--config", str(shop / "deoreo.toml"), "--parallel", "2", "--max-runs", str(most)]) == 3
        assert f"Stopped at the limit of {most} new runs. The answers so far are saved" in capsys.readouterr().err
        (shop / ".deoreo" / "runs.jsonl").unlink()


def test_ctrl_c_does_not_wait_for_the_other_checks():
    go, finished = threading.Event(), []

    def ask(check, kept, n):
        if check == "a":
            raise KeyboardInterrupt
        go.wait(5)
        finished.append(check)
        return [True] * n

    with pytest.raises(KeyboardInterrupt):
        search([1, 2], ["a", "b"], ask, workers=2)
    assert finished == []
    go.set()


def test_ctrl_c_message(shop, capsys, monkeypatch):
    def interrupted(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.Runner, "reads_the_file", interrupted)
    assert cli.main(["run", "--config", str(shop / "deoreo.toml")]) == 130
    assert "The answers so far are saved" in capsys.readouterr().err


def test_damaged_store_costs_one_line_at_most(shop, capsys):
    args = ["run", "--config", str(shop / "deoreo.toml")]
    agent = shop / "agent.py"
    agent.write_text(agent.read_text(encoding="utf-8").replace('"4"', '"4\\n\\u2028\ud559\\ud800"'), encoding="utf-8")
    assert cli.main(args) == 0
    assert cli.main(args) == 0
    assert "Runs: 0 new, 34 saved" in capsys.readouterr().out  # a line separator inside an answer does not split its row
    store = shop / ".deoreo" / "runs.jsonl"
    store.write_bytes(store.read_bytes()[:-20] + b"\xed\x95")  # cut off in the middle of a letter
    assert cli.main(args) == 0
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Runs: 1 new" in out and "Runs: 0 new, 34 saved" in out


def test_folder_of_the_project_itself_can_be_resumed(shop, capsys):
    t = shop / "deoreo.toml"
    t.write_text(t.read_text(encoding="utf-8") + 'folder = "."\n', encoding="utf-8")
    (shop / "log").write_text("", encoding="utf-8")
    c = config.load(t)
    before = runner._digest(shop, c.own)
    (shop / ".deoreo").mkdir()
    for f in (shop / ".deoreo" / "runs.jsonl", c.shorter, c.diff):
        f.write_text("", encoding="utf-8")
    assert runner._digest(shop, c.own) == before
    (shop / "new.txt").write_text("", encoding="utf-8")
    assert runner._digest(shop, c.own) != before


def test_nothing_of_the_user_is_overwritten(shop, capsys):
    args = ["run", "--config", str(shop / "deoreo.toml")]
    for name in ("CLAUDE.md", "deoreo.toml", "CLAUDE.shorter.md"):
        assert cli.main([*args, "--json", str(shop / name)]) == 1
        assert "--json would overwrite" in capsys.readouterr().err
    assert calls(shop) == 0
    (shop / "CLAUDE.shorter.diff").write_text("mine", encoding="utf-8")
    assert cli.main(args) == 0
    assert "CLAUDE.shorter.diff was not written by deoreo" in capsys.readouterr().out
    assert (shop / "CLAUDE.shorter.diff").read_text(encoding="utf-8") == "mine" and not (shop / "CLAUDE.shorter.md").exists()
    assert (shop / "CLAUDE.md").read_text(encoding="utf-8") == FILE


def test_agent_output_is_read_as_claude_json_only_when_it_is():
    assert runner._answer('{"result": 4}') == {"answer": '{"result": 4}'}
    assert runner._answer('{"type": "result", "result": "x", "total_cost_usd": 0.5}') == {"answer": "x", "cost": 0.5}
    with pytest.raises(RuntimeError, match="error_max_turns"):
        runner._answer('{"type": "result", "subtype": "error_max_turns", "is_error": true}')


def test_agent_that_ignores_the_file_is_refused(shop, capsys):
    t = shop / "agent.py"
    t.write_text(t.read_text(encoding="utf-8").replace('rules = open(sys.argv[1], encoding="utf-8").read()', 'rules = ""'), encoding="utf-8")
    assert cli.main(["run", "--config", str(shop / "deoreo.toml")]) == 3
    assert "does not seem to read the instruction file" in capsys.readouterr().err
    assert calls(shop) == 2


def test_agent_error_is_not_a_failed_check(shop, capsys):
    (shop / "agent.py").write_text("import sys; sys.exit('no credit')", encoding="utf-8")
    assert cli.main(["run", "--config", str(shop / "deoreo.toml")]) == 3
    assert "not counted as a failed check" in (err := capsys.readouterr().err) and "no credit" in err


def test_check_command_and_folder(shop):
    (shop / "seed").mkdir()
    (shop / "seed" / "want.txt").write_text("4", encoding="utf-8")
    (shop / "check.py").write_text("import sys; sys.exit(sys.stdin.read().strip() != open('want.txt').read())", encoding="utf-8")
    run = json.dumps(subprocess.list2cmdline([sys.executable, str(shop / "check.py")]))
    text = (shop / "deoreo.toml").read_text(encoding="utf-8").split("[[check]]")[0]
    (shop / "deoreo.toml").write_text(text + f'[[check]]\nname = "r"\nprompt = "2 + 2"\nrun = {run}\nfolder = "seed"\n', encoding="utf-8")
    c = config.load(shop / "deoreo.toml")
    r = runner.Runner(c, Document(FILE), shop / ".deoreo" / "runs.jsonl")
    assert r.ask("r", {1}, 2) == [True, True]
    (shop / "seed" / "want.txt").write_text("5", encoding="utf-8")
    r2 = runner.Runner(c, Document(FILE), shop / ".deoreo" / "runs.jsonl")
    assert r2.ask("r", {1}, 1) == [False] and r2.new == 1  # a changed folder is a new question
    r.close()
    r2.close()


def test_checks_with_one_prompt_share_answers_but_never_count_one_twice(shop):
    c = config.load(shop / "deoreo.toml")
    c.checks = [config.Check("a", "2 + 2", "4"), config.Check("b", "2 + 2", "5")]
    r = runner.Runner(c, Document(FILE), shop / ".deoreo" / "runs.jsonl")
    assert r.ask("a", {1}, 2) == [True, True] and r.ask("b", {1}, 2) == [False, False]
    assert (r.new, r.reused) == (2, 2)
    r.ask("a", {1}, 1)
    assert r.new == 3
    r.close()


def test_keep_finds_a_phrase_across_a_line_break(shop, capsys):
    text = "# Never push to main\n\n- Commit subjects start with docs: always.\n- Never delete\n  customer data.\n"
    (shop / "CLAUDE.md").write_text(text, encoding="utf-8")
    t = shop / "deoreo.toml"
    base = t.read_text(encoding="utf-8").replace('["commit"]', '["commit", "data"]')
    t.write_text('keep = ["delete customer data"]\n' + base, encoding="utf-8")
    cli.main(["run", "--config", str(t)])
    assert "Nothing to remove." in capsys.readouterr().out
    # Words that protect nothing are refused before anything is run or removed.
    t.write_text('keep = ["push to main"]\n' + base, encoding="utf-8")
    before = calls(shop)
    assert cli.main(["run", "--config", str(t)]) == 1
    assert 'contains "push to main", so it would protect nothing' in capsys.readouterr().err
    assert calls(shop) == before


def test_about_words_are_not_found_inside_other_words(shop, capsys):
    units = Document("- Never print secrets.\n- Improve the price table.\n- PR titles are short.\n- Use the latest image.\n- Commits\n  are small.\n").units

    def about(word):
        return config.coverage(units, [config.Check("c", "x", about=[word])])["c"]

    assert (about("PR"), about("test"), about("commit"), about("commits are"), about("title")) == ([3], [], [5], [5], [3])
    t = shop / "deoreo.toml"
    t.write_text(t.read_text(encoding="utf-8").replace('["sums"]', '["adding up"]'), encoding="utf-8")
    assert cli.main(["plan", "--config", str(t)]) == 0
    assert 'No unit contains the about words of the check "sums": adding up.' in capsys.readouterr().out


def test_a_check_command_that_does_not_exist_is_not_a_failed_check(shop, capsys):
    t = shop / "deoreo.toml"
    t.write_text(t.read_text(encoding="utf-8") + 'run = "exit 127"\n', encoding="utf-8")
    assert cli.main(["run", "--config", str(t)]) == 3
    assert "The run command of the check sums: it cannot be started." in capsys.readouterr().err


def test_json_never_replaces_the_saved_answers(shop, capsys):
    args = ["run", "--config", str(shop / "deoreo.toml")]
    assert cli.main([*args, "--json", str(shop / "nowhere" / "x.json")]) == 1
    assert calls(shop) == 0
    assert cli.main(args) == 0
    assert cli.main([*args, "--json", str(shop / ".deoreo" / "runs.jsonl")]) == 1
    assert "--json would overwrite" in capsys.readouterr().err
    assert cli.main(args) == 0
    assert "Runs: 0 new, 34 saved" in capsys.readouterr().out


def test_plan_runs_nothing(shop, capsys):
    assert cli.main(["plan", "--config", str(shop / "deoreo.toml"), "--cost-per-run", "0.01"]) == 0
    out = capsys.readouterr().out
    assert calls(shop) == 0
    assert "1 of 4 units have no check" in out
    # nothing needed: probe 1 and 9 for each of 3 checks.
    # One needed each: probe 1 and 3 full, 2 empty, 3 alone, 2 without it. All units then stay, so the proposed file is the full one.
    # One at a time: 3 + 3*3 + 2 each.
    assert re.search(r"28  if the model does everything without the file, \$0.28", out)
    assert re.search(r"31  if each check needs one unit it seems to be about, \$0.31", out)
    assert re.search(r"42  for comparison, taking units away one at a time, \$0.42", out)


@pytest.mark.parametrize(
    "text, message",
    [
        ("file = 1", "add the instruction file"),
        ('file = "CLAUDE.md"', "at least one [[check]]"),
        ('file = "CLAUDE.md"\nfiel = 1', "unknown setting fiel"),
        ('file = "CLAUDE.md"\n[[check]]\nprompt = "x"', "say what passes"),
        ('file = "CLAUDE.md"\n[[check]]\nprompt = "x"\nexpect = "("', "not a valid regular expression"),
        ('file = "nope.md"\n[[check]]\nprompt = "x"\nexpect = "a"', "Cannot read"),
        ("file = ", "not valid TOML"),
        ('file = "CLAUDE.md"\ncheck = [1]', "at least one [[check]]"),
        ('file = "CLAUDE.md"\n[agent]\ncomand = ["x"]\n[[check]]\nprompt = "x"\nexpect = "a"', "unknown setting comand"),
    ],
)
def test_clear_errors(tmp_path, capsys, text, message):
    (tmp_path / "CLAUDE.md").write_text("- a\n", encoding="utf-8")
    (tmp_path / "deoreo.toml").write_text(text, encoding="utf-8")
    assert cli.main(["plan", "--config", str(tmp_path / "deoreo.toml")]) == 1
    assert message in capsys.readouterr().err


def test_init_writes_a_file_that_loads(tmp_path, capsys):
    (tmp_path / "AGENTS.md").write_text("- Commit often.\n", encoding="utf-8")
    assert cli.main(["init", str(tmp_path / "AGENTS.md")]) == 0
    c = config.load(tmp_path / "deoreo.toml")
    assert c.command == config.AGENT and c.checks[0].matches("docs: fix typo")
    assert cli.main(["init", str(tmp_path / "AGENTS.md")]) == 1


def test_example_loads():
    c = config.load(Path(__file__).parent.parent / "examples" / "deoreo.toml")
    units = Document(config.read_text(c.file)).units
    assert len(units) == 12 and config.coverage(units, c.checks)["price format"] == [9, 10]


def test_coverage_guess_and_prompt_filling():
    units = Document("- Commit subjects are short.\n- Paint cranes red.\n").units
    assert config.coverage(units, [config.Check("c", "Write a commit message", "x")]) == {"c": [1]}
    assert runner._fill("say {prompt}", {"{file}": "F", "{prompt}": "use {file}"}) == "say use {file}"
