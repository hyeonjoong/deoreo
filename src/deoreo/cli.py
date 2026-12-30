from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
import random
import sys
from pathlib import Path

from . import __version__, simulate
from .config import AGENT, FILE, SAMPLE, ConfigError, contains, coverage, load, read_text
from .lint import lint, sizes
from .runner import Runner, Stopped, average_cost
from .search import BROKEN, FAILS, FOLLOWS, NEEDS, UNSTABLE, Rule, search
from .units import Document, tokens


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="deoreo", description="Find out which parts of an instruction file matter, by taking parts away and testing.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text):
        return sub.add_parser(name, help=text, description=text)

    p = cmd("lint", "look for duplicates, contradictions, dead paths and vague lines, without running an agent")
    p.add_argument("file", type=Path)
    p.add_argument("--strict", action="store_true", help="exit with 1 if anything is found")
    p = cmd("init", f"write a {FILE} to fill in")
    p.add_argument("file", type=Path, help="the instruction file, such as CLAUDE.md")
    for name, text in (("plan", "show the units, what the checks cover and the expected runs, without running an agent"), ("run", "test, and write a shorter file next to the original")):
        p = cmd(name, text)
        p.add_argument("--config", type=Path, default=Path(FILE), help=f"default {FILE}")
        p.add_argument("--by", choices=["rule", "section"], default="rule", help="size of the parts to take away, default rule")
        p.add_argument("--drop-uncovered", action="store_true", help="also propose to remove units that no check seems to cover")
        rule_options(p)
        if name == "plan":
            p.add_argument("--cost-per-run", type=float, help="in dollars, if no run has been saved yet")
        else:
            p.add_argument("--max-runs", type=int, default=200, help="stop after this many new agent runs, default 200")
            p.add_argument("--parallel", type=int, default=4, help="agent runs at the same time, default 4")
            p.add_argument("--timeout", type=int, default=300, help="seconds for one agent run, default 300")
            p.add_argument("--json", type=Path, metavar="FILE", help="also write the result as JSON")
    p = cmd("simulate", "test the search on a pretend agent with known needed rules")
    p.add_argument("--units", type=int, default=24)
    p.add_argument("--trials", type=int, default=200)
    p.add_argument("--with-rule", type=float, default=0.97, help="pass rate when the needed rules are there, default 0.97")
    p.add_argument("--without-rule", type=float, default=0.05, help="pass rate when they are not, default 0.05")
    rule_options(p)
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return {"lint": do_lint, "init": do_init, "plan": do_plan, "run": do_run, "simulate": do_simulate}[a.cmd](a)
    except (ConfigError, ValueError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Stopped as e:
        print(f"\n{e}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("\nStopped." + (" The answers so far are saved: run again to go on from here." if a.cmd == "run" else ""), file=sys.stderr)
        return 130


def rule_options(p):
    p.add_argument("--error", type=float, default=0.05, help="chance of a wrong decision to accept in each comparison, for true pass rates of 0.9 or more and 0.3 or less, default 0.05. Lower means more runs")
    p.add_argument("--most", type=int, default=9, help="runs per comparison before it counts as unclear, default 9")


def short(text: str, width: int = 70) -> str:
    return text if len(text) <= width else text[: width - 3].rstrip() + "..."


def do_lint(a) -> int:
    text = read_text(a.file)
    found = lint(text, a.file.resolve().parent)
    for line, kind, message in found:
        print(f"{a.file.name}:{line}: {kind}: {message}")
    print(f"{len(found)} finding{'s' * (len(found) != 1)}." if found else "No findings.")
    total = tokens(text)
    print(f"\nSize: about {total} tokens.")
    for name, n, t in sorted(sizes(text), key=lambda r: -r[2]):
        print(f"  {t:6}  {t / max(total, 1):4.0%}  {short(name, 50)} ({n} unit{'s' * (n != 1)})")
    return 1 if a.strict and found else 0


def do_init(a) -> int:
    read_text(a.file)
    target = a.file.parent / FILE
    if target.exists():
        raise ConfigError(f"{target} is already there. It was not changed.")
    target.write_text(SAMPLE.format(file=json.dumps(a.file.name, ensure_ascii=False), command=", ".join(json.dumps(x) for x in AGENT)), encoding="utf-8")
    print(f"Wrote {target}. Replace the example check, then run: deoreo plan --config {target}")
    return 0


def prepare(a):
    config = load(a.config)
    doc = Document(read_text(config.file), a.by)
    if not doc.units:
        raise ConfigError(f"{config.file} has nothing to take away.")
    pinned = {u.id for u in doc.units if any(contains(u.text, k) for k in config.keep)}
    if lost := [k for k in config.keep if not any(contains(u.text, k) for u in doc.units)]:
        raise ConfigError(f'keep: no line that can be removed contains "{lost[0]}", so it would protect nothing. Headings do not count. Use words of the rule itself.')
    return config, doc, coverage(doc.units, config.checks), pinned, Rule(error=a.error, most=a.most)


def expected_runs(ids: list, checks: list, about: dict, needs: str, rule: Rule, tries: int = 40) -> int:
    """Mean runs of the real search against a steady pretend agent. needs: nothing, a unit the check is about, or any unit, drawn at random."""
    total = 0
    for seed in range(tries):
        rng = random.Random(seed)
        places = {c: about[c] or ids if needs == "about" else ids for c in checks}
        groups = {c: [] if needs == "nothing" else [[rng.choice(places[c])]] for c in checks}
        w = simulate.World(groups, {}, 1.0, 0.0, rng)
        search(ids, checks, w.ask, rule, about)
        total += w.runs
    return round(total / tries)


def do_plan(a) -> int:
    config, doc, about, pinned, rule = prepare(a)
    names, ids = [c.name for c in config.checks], doc.ids
    print(f"{config.file.name}: {len(ids)} units, about {tokens(doc.text)} tokens, {len(names)} check{'s' * (len(names) != 1)}\n")
    covered = {i: [n for n in names if i in about[n]] for i in ids}
    for u in doc.units:
        note = ", ".join(covered[u.id]) or "no check"
        print(f"  {u.id:3}  line {u.start:<4} {short(u.label, 60):60}  {note}{'  (kept by your settings)' if u.id in pinned else ''}")
    uncovered = [i for i in ids if not covered[i]]
    if uncovered:
        fate = "They will be proposed for removal unless a check turns out to need them." if a.drop_uncovered else "They stay in the proposed file. Add checks to test them."
        print(f"\n{len(uncovered)} of {len(ids)} units have no check. {fate}")
    if any(not c.about for c in config.checks):
        print("Coverage is guessed from shared words where a check has no about setting.")
    for c in config.checks:
        if c.about and not about[c.name]:
            print(f'No unit contains the about words of the check "{c.name}": {", ".join(c.about)}. Use words that stand in the line you mean.')
    low, middle, high = (1 + expected_runs(ids, names, about, n, rule) for n in ("nothing", "about", "any"))
    pairs = simulate.World({c: [[ids[0]]] for c in names}, {}, 1.0, 0.0, random.Random(0))
    simulate.one_at_a_time(ids, names, pairs.ask, rule)
    cost = average_cost(config.path.parent / ".deoreo" / "runs.jsonl")
    source = "the mean of your saved runs"
    if a.cost_per_run is not None:
        cost, source = a.cost_per_run, "your figure"

    def money(runs):
        return f", ${runs * cost:.2f}" if cost is not None else ""

    print("\nExpected agent runs, if outcomes are steady (more if they vary):")
    print(f"  {low:5}  if the model does everything without the file{money(low)}")
    print(f"  {middle:5}  if each check needs one unit it seems to be about{money(middle)}")
    print(f"  {high:5}  if each check needs one unit somewhere in the file{money(high)}")
    print(f"  {pairs.runs:5}  for comparison, taking units away one at a time{money(pairs.runs)}")
    print(f"Cost uses {source}, ${cost:.4f} per run." if cost is not None else "No cost is known before the first run. Give --cost-per-run to see one.")
    print("Nothing was run.")
    return 0


def do_run(a) -> int:
    if a.max_runs < 1 or a.parallel < 1 or a.timeout < 1:
        raise ConfigError("--max-runs, --parallel and --timeout must be at least 1.")
    config, doc, about, pinned, rule = prepare(a)
    store = config.path.parent / ".deoreo" / "runs.jsonl"
    if a.json and a.json.resolve() in {p.resolve() for p in (config.file, config.path, config.shorter, config.diff, store)}:
        raise ConfigError(f"--json would overwrite {a.json}. Give another name.")
    if a.json and not a.json.parent.is_dir():
        raise ConfigError(f"--json: there is no folder {a.json.parent}.")

    def progress(r):
        if sys.stderr.isatty():
            print(f"\r{r.new} new runs", end="", file=sys.stderr, flush=True)

    runner = Runner(config, doc, store, a.parallel, a.max_runs, a.timeout, progress)
    try:
        if not runner.reads_the_file():
            raise Stopped(
                "The agent does not seem to read the instruction file: a code word written there did not come back. "
                "Every line would look useless, so nothing was tested. Check the command under [agent]. It has to load {file}. "
                "If you change a script and not the command, delete the .deoreo folder too, because saved answers are used again."
            )
        result = search(doc.ids, [c.name for c in config.checks], runner.ask, rule, about, pinned, a.drop_uncovered, workers=min(a.parallel, len(config.checks)))
    finally:
        runner.close()
    if sys.stderr.isatty():
        print(file=sys.stderr)
    rows = verdicts(doc, result, about, pinned)
    report(config, doc, result, rows, a.drop_uncovered)
    if any(not c.about for c in config.checks):
        print("Which lines a check is about was guessed from shared words where it has no about setting.")
    cost = f", ${sum(runner.costs):.2f}" if runner.costs else ""
    print(f"\nRuns: {runner.new} new{cost}, {runner.reused} saved from before.")
    write(config, doc, result)
    if a.json:
        data = {
            "file": config.file.name,
            "units": [{"id": u.id, "line": u.start, "text": u.text, "verdict": v, "reason": why, "kept": u.id in result.keep} for u, v, why in rows],
            "checks": [{"name": r.name, "state": r.state, "full": r.full, "empty": r.empty, "proposed": r.final, "proposed_ok": r.final_ok} for r in result.checks.values()],
            "tokens": {"original": tokens(doc.text), "proposed": tokens(doc.render(result.keep))},
        }
        a.json.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result.ok else 2


def verdicts(doc, result, about, pinned) -> list:
    """(unit, verdict, reason) for every unit."""
    usable = {FOLLOWS, NEEDS, BROKEN}
    out = []
    for u in doc.units:
        mine = [result.checks[n] for n, units in about.items() if u.id in units]
        good = [r for r in mine if r.state in usable and r.final_ok]
        bad = ", ".join(r.name for r in mine if r not in good)
        if u.id in result.needed:
            v, why = "needed", "without it this fails: " + ", ".join(result.needed[u.id])
            if u.id in result.harmful:
                why += ". But it breaks: " + ", ".join(result.harmful[u.id])
        elif u.id in result.harmful:
            v, why = "harmful", "with it this fails: " + ", ".join(result.harmful[u.id])
        elif good:
            v = "no difference"
            why = "its checks pass even with an empty file" if all(r.state == FOLLOWS for r in good) else "the checks pass without it"
            if bad:
                why += ". Could not be used: " + bad
        elif mine:
            v, why = "not covered", "its check could not be used: " + bad
        else:
            v, why = "not covered", "no check is about it"
        if u.id in result.shared:
            why += ". Another line that stays does the same for: " + ", ".join(result.shared[u.id]) + ". Do not remove both"
        if u.id in pinned and v != "needed":
            why += ". Kept by your settings"
        out.append((u, v, why))
    return out


def report(config, doc, result, rows, dropping) -> None:
    def rate(t):
        return f"{t[0]}/{t[1]}" if t[1] else "-"

    width = max(5, *(len(short(n, 40)) for n in result.checks))
    print(f"{'Check':{width}}  full file  no file  proposed")
    for r in result.checks.values():
        print(f"{short(r.name, 40):{width}}  {rate(r.full):9}  {rate(r.empty):7}  {rate(r.final):8}  {r.state}")
    for r in result.checks.values():
        if r.final_ok and r.final[0] * r.full[1] < r.full[0] * r.final[1]:
            print(f"{r.name} passed less often with the proposed file ({rate(r.final)}) than with the full one ({rate(r.full)}). These are too few runs to tell a small drop from chance.")
    for kind in ("needed", "harmful", "no difference", "not covered"):
        some = [(u, why) for u, v, why in rows if v == kind]
        if some:
            print(f"\n{kind} ({len(some)})")
            for u, why in some:
                print(f"  line {u.start:<4} {short(u.label)}\n            {why}")
    if any(r.state in (FAILS, UNSTABLE) for r in result.checks.values()):
        print("\nA check that fails or wavers with the full file says nothing about single lines. Fix the check or the file first.")
    print(f'\n"No difference" is about {"this check" if len(result.checks) == 1 else f"these {len(result.checks)} checks"} and this agent command only, and a small loss would not show.', end="")
    print(" Units without a check were removed too, as you asked." if dropping else "")


def write(config, doc, result) -> None:
    if not result.ok:
        print("No shorter file was written: not every usable check passed with the units that were left." + (f" {config.shorter.name} is from an earlier run." if config.shorter.exists() else ""))
        return
    new, old = doc.render(result.keep), doc.text
    if new == old:
        print("Nothing to remove. No shorter file was written.")
        return
    file, shorter, diff = config.file, config.shorter, config.diff
    lines = difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), file.name, shorter.name)
    texts = {shorter: new, diff: "".join(x if x.endswith("\n") else x + "\n" for x in lines)}
    mark = config.path.parent / ".deoreo" / "written.txt"
    ours = set(mark.read_text(encoding="utf-8").split()) if mark.is_file() else set()
    for path, text in texts.items():
        if path.is_symlink() or path.exists() and (path.samefile(file) or _hash(path.read_bytes()) not in ours | {_hash(text.encode("utf-8"))}):
            print(f"{path} was not written by deoreo or was changed since, and is left alone. Nothing was written. Move it away and run again. That costs no new runs.")
            return
    for path, text in texts.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    mark.write_text("\n".join(sorted(ours | {_hash(t.encode("utf-8")) for t in texts.values()})) + "\n", encoding="utf-8")
    a, b = tokens(old), tokens(new)
    print(f"Wrote {shorter.name} and {diff.name}: about {b} tokens instead of {a}, {1 - b / max(a, 1):.0%} less. {file.name} was not changed.")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def do_simulate(a) -> int:
    if a.units < 7 or a.trials < 1:
        raise ConfigError("Use at least 7 units and 1 trial.")
    if not (0 <= a.without_rule <= 1 and 0 <= a.with_rule <= 1) or math.isclose(a.with_rule, a.without_rule):
        raise ConfigError("The two pass rates must differ and lie between 0 and 1.")
    print(f"{a.units} units, 6 checks, {a.trials} trials. Pass rate {a.with_rule:g} with the needed rules and {a.without_rule:g} without.")
    print(f"{'':30}  exactly right  all checks work  mean runs")
    for name, exact, works, runs in simulate.table(a.units, a.with_rule, a.without_rule, a.trials, rule=Rule(error=a.error, most=a.most)):
        print(f"{name:30}  {exact:13.0%}  {works:15.0%}  {runs:9.0f}")
    return 0
