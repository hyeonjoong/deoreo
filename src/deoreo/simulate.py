"""A pretend agent with known needed rules, to see how often the search finds the truth and what it costs."""

from __future__ import annotations

import random
from dataclasses import dataclass

from .search import Rule, one_at_a_time, search


@dataclass
class World:
    """needs: for each check, groups of units. The check is met when every group has one unit in the file and no bad unit is."""

    needs: dict
    bad: dict
    hit: float  # pass rate when met
    miss: float  # pass rate when not
    rng: random.Random
    runs: int = 0

    def met(self, check, kept) -> bool:
        return all(set(g) & set(kept) for g in self.needs[check]) and not set(self.bad.get(check, ())) & set(kept)

    def ask(self, check, kept, n):
        self.runs += n
        rate = self.hit if self.met(check, kept) else self.miss
        return [self.rng.random() < rate for _ in range(n)]


def world(units: int, hit: float, miss: float, rng: random.Random, twins: bool = False) -> World:
    """Six checks: three need one unit, one needs two, one is met without the file, one is broken by a unit."""
    pick = rng.sample(range(1, units + 1), 7)
    groups = {"a": [[pick[0]]], "b": [[pick[1]]], "c": [[pick[2]]], "d": [[pick[3]], [pick[4]]], "e": [], "f": []}
    if twins:
        groups["a"] = [[pick[0], pick[6]]]
    return World(groups, {"f": [pick[5]]}, hit, miss, rng)


def trial(units: int, hit: float, miss: float, seed: int, guess: float = 0.0, twins: bool = False, rule: Rule | None = None) -> dict:
    """guess is the chance that a check's own words point at the unit it needs."""
    rng = random.Random(seed)
    w = world(units, hit, miss, rng, twins)
    ids, checks = list(range(1, units + 1)), list(w.needs)
    truth = {i for groups in w.needs.values() for g in groups if len(g) == 1 for i in g}
    about = {c: [i for g in w.needs[c] for i in g if rng.random() < guess] + rng.sample(ids, 1) for c in checks} if guess else {}
    out = {}
    r = search(ids, checks, w.ask, rule, about, drop_uncovered=True)
    everything_met = all(w.met(c, r.keep) for c in checks)
    out["deoreo"] = (w.runs, _exact(truth, r.keep, w), everything_met)
    for name, control in (("one at a time", False), ("one at a time, control first", True)):
        w.runs = 0
        kept = set(one_at_a_time(ids, checks, w.ask, rule, control))
        out[name] = (w.runs, _exact(truth, kept, w), all(w.met(c, kept) for c in checks))
    return out


def _exact(truth, kept, w) -> bool:
    """Exactly the needed units, where one of two twins is enough."""
    kept = set(kept)
    twins = [set(g) for groups in w.needs.values() for g in groups if len(g) > 1]
    return truth <= kept and all(len(kept & t) == 1 for t in twins) and kept <= truth | set().union(*twins)


def table(units: int, hit: float, miss: float, trials: int, guess: float = 0.0, twins: bool = False, rule: Rule | None = None) -> list:
    """Rows of method, share of trials with exactly the right units, share where every check still works, mean runs."""
    rows: dict = {}
    for seed in range(trials):
        for name, got in trial(units, hit, miss, seed, guess, twins, rule).items():
            rows.setdefault(name, []).append(got)
    return [(name, sum(g[1] for g in got) / trials, sum(g[2] for g in got) / trials, sum(g[0] for g in got) / trials) for name, got in rows.items()]
