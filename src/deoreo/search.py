"""Find the units that matter with few agent runs, when a run can pass or fail by chance.

A check asks a question of a set of units: does the agent still pass with only these in the file?
ask(check, kept, n) runs the agent n more times and returns n booleans. Nothing here knows about agents,
so the same code is tested on a simulated one.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

Ask = Callable[[str, frozenset, int], list]

FOLLOWS = "passes without the file"
NEEDS = "needs the file"
BROKEN = "broken by the file"
FAILS = "fails with and without the file"
UNSTABLE = "unstable with the full file"


@dataclass(frozen=True)
class Rule:
    """Wald's sequential test: is the pass rate nearer to good or to bad? Stop as soon as the answer is clear."""

    good: float = 0.9
    bad: float = 0.3
    error: float = 0.05
    most: int = 9

    def __post_init__(self):
        if not 0 < self.bad < self.good < 1 or not 0 < self.error < 0.5 or self.most < 1:
            raise ValueError("The decision rule needs 0 < bad < good < 1, 0 < error < 0.5 and at least one run.")
        if self.verdict(self.most, 0) != "pass":
            raise ValueError(f"With --error {self.error:g} even {self.most} passes out of {self.most} settle nothing. Raise --most.")

    def verdict(self, passed: int, failed: int) -> str | None:
        """pass, fail, unclear (the limit is reached) or None (run more)."""
        score = passed * math.log(self.good / self.bad) + failed * math.log((1 - self.good) / (1 - self.bad))
        limit = math.log((1 - self.error) / self.error)
        if score >= limit:
            return "pass"
        if score <= -limit:
            return "fail"
        return "unclear" if passed + failed >= self.most else None

    def ahead(self, passed: int, failed: int) -> int:
        """How many runs are needed at the very least before the next decision. These can run side by side."""
        for n in range(1, self.most + 1):
            if self.verdict(passed + n, failed) or self.verdict(passed, failed + n):
                return n
        return 1


@dataclass
class CheckResult:
    name: str
    state: str = ""
    needed: list = field(default_factory=list)
    harmful: list = field(default_factory=list)
    full: tuple = (0, 0)  # passed, runs
    empty: tuple = (0, 0)
    final: tuple = (0, 0)
    final_ok: bool | None = None


@dataclass
class Result:
    checks: dict
    keep: list
    needed: dict  # unit to names of the checks that break without it
    harmful: dict  # unit to names of the checks it breaks
    ok: bool  # every usable check passes with the kept units
    shared: dict = field(default_factory=dict)  # kept unit to names of the checks it serves together with another kept unit


class Decider:
    """Asks until the sequential test is settled, and remembers the answer."""

    def __init__(self, ask: Ask, rule: Rule):
        self.ask, self.rule = ask, rule
        self.seen: dict = {}

    def verdict(self, check: str, kept) -> str:
        key = (check, frozenset(kept))
        passed, failed = self.seen.get(key, (0, 0))
        while (v := self.rule.verdict(passed, failed)) is None:
            got = self.ask(check, key[1], self.rule.ahead(passed, failed))
            passed, failed = passed + sum(map(bool, got)), failed + sum(not x for x in got)
            self.seen[key] = (passed, failed)
        return v

    def passes(self, check: str, kept) -> bool:
        """Unclear counts as not passing, so doubt keeps a unit in the file."""
        return self.verdict(check, kept) == "pass"

    def count(self, check: str, kept) -> tuple:
        p, f = self.seen.get((check, frozenset(kept)), (0, 0))
        return p, p + f


def minimal(items: list, passes: Callable[[list], bool], first: int = 0) -> list:
    """A smallest-by-removal subset that passes, given that all items pass and none do not.

    Binary search finds the shortest passing prefix. Its last item is needed. Repeat with that item fixed.
    first is a guess: the answer may lie within the first that many items.
    """
    found: list = []
    pool = list(items)
    while pool:
        low, high = 0, len(pool)
        while high - low > 1:
            middle = first if low < first < high else (low + high) // 2
            first = 0
            if passes(found + pool[:middle]):
                high = middle
            else:
                low = middle
        found.append(pool[high - 1])
        pool = pool[: high - 1]
        if pool and passes(found):
            break
    return found


def search(ids: list, checks: list, ask: Ask, rule: Rule | None = None, about: dict | None = None, pinned=(), drop_uncovered: bool = False, workers: int = 1) -> Result:
    """about maps a check to the units it seems to cover. They are tried first, and units no check covers are kept."""
    d = Decider(ask, rule or Rule())
    about = about or {}
    full, everything = list(ids), set(ids)

    def one(name: str) -> CheckResult:
        r = CheckResult(name)
        with_file, without = d.verdict(name, full), d.passes(name, [])
        r.full, r.empty = d.count(name, full), d.count(name, [])
        guess = [i for i in full if i in set(about.get(name, ()))]
        order = guess + [i for i in full if i not in set(guess)]
        if with_file == "unclear":
            r.state = UNSTABLE
        elif with_file == "pass":
            r.state = FOLLOWS if without else NEEDS
            if not without:
                r.needed = minimal(order, lambda kept: d.passes(name, kept), len(guess))
        elif without:
            r.state = BROKEN
            r.harmful = minimal(order, lambda gone: d.passes(name, everything - set(gone)), len(guess))
        else:
            r.state = FAILS
        return r

    if workers > 1:
        pool = ThreadPoolExecutor(workers)
        try:
            results = {r.name: r for r in pool.map(one, checks)}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)  # after Ctrl-C the other checks must not go on
    else:
        results = {name: one(name) for name in checks}
    usable = [r for r in results.values() if r.state in (FOLLOWS, NEEDS, BROKEN)]

    pinned = set(pinned)
    # A check that cannot be used says nothing about its units, so they count as uncovered and stay.
    covered = {i for r in usable for i in about.get(r.name, ())}
    spare = set() if drop_uncovered else everything - covered
    harmful = {i for r in usable for i in r.harmful}
    needed = {i for r in usable for i in r.needed}
    keep = needed | pinned | (spare - harmful)

    # A unit found by the search may be a chance result or have a twin that stays. Take each one away once more.
    trimmed = set()
    for unit in sorted(needed):
        users = [r for r in usable if unit in r.needed]
        for r in users:
            if d.passes(r.name, keep - {unit}):
                r.needed.remove(unit)
                trimmed.add(r.name)
        if not any(unit in r.needed for r in users) and unit not in pinned:
            keep = keep - {unit}

    # The unit taken away may have a twin that stays and does its work now. Without this step the twin would look useless too.
    shared: dict = {}
    for r in (r for r in usable if r.name in trimmed):
        base = set(r.needed)
        rest = [i for i in full if i in keep and i not in base]
        if not rest or d.passes(r.name, base) or not d.passes(r.name, keep):
            continue
        for unit in minimal(rest, lambda extra, r=r, base=base: d.passes(r.name, base | set(extra))):
            if d.passes(r.name, keep - {unit}):
                shared.setdefault(unit, []).append(r.name)
            else:
                r.needed.append(unit)

    # The checks were searched one at a time. Now they all face the same proposed file.
    ok = False
    for _ in range(3):
        failing = [r for r in usable if not d.passes(r.name, keep)]
        if not failing:
            ok = True
            break
        added = set()
        for r in failing:
            rest = [i for i in full if i not in keep and i not in harmful]
            if rest and d.passes(r.name, keep | set(rest)):
                more = minimal(rest, lambda extra, r=r, base=keep: d.passes(r.name, base | set(extra)))
                r.needed += more
                added |= set(more)
        if not added:
            break
        keep = keep | added
    for r in usable:
        r.final, r.final_ok = d.count(r.name, keep), d.passes(r.name, keep)

    def by_unit(field_name):
        out: dict = {}
        for r in usable:
            for i in getattr(r, field_name):
                out.setdefault(i, []).append(r.name)
        return out

    return Result(results, sorted(keep), by_unit("needed"), by_unit("harmful"), ok and bool(usable), shared)


def one_at_a_time(ids: list, checks: list, ask: Ask, rule: Rule | None = None, control: bool = False) -> dict:
    """The plain way, for comparison: remove each unit alone and see whether each check still passes."""
    d = Decider(ask, rule or Rule())
    needed: dict = {}
    for name in checks:
        if not d.passes(name, ids) or (control and d.passes(name, [])):
            continue
        for i in ids:
            if not d.passes(name, [x for x in ids if x != i]):
                needed.setdefault(i, []).append(name)
    return needed
