"""Run the agent in an empty folder, remember every answer on disk and never run the same thing twice."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import Check, Config


class Stopped(RuntimeError):
    """The run ended early. What was answered so far is saved."""


CODE = "TAMARIND-4172"


class Runner:
    def __init__(self, config: Config, document, store: Path, parallel: int = 4, most: int | None = None, timeout: int = 300, progress=None):
        self.config, self.doc, self.store = config, document, store
        self.most, self.timeout, self.progress = most, timeout, progress
        self.checks = {c.name: c for c in config.checks}
        self.pool = ThreadPoolExecutor(max_workers=parallel)
        self.lock = threading.Lock()
        self.saved: dict = {}
        self.used: dict = {}
        self.new = self.reused = 0
        self.stop = False
        self.why = "Stopped."
        self.cut = False
        self.costs: list = []
        self.folders = {c.name: _digest(c.folder, config.own) for c in config.checks if c.folder}
        if store.is_file():
            text = store.read_text(encoding="utf-8", errors="replace")
            self.cut = bool(text) and not text.endswith("\n")
            for line in text.splitlines():
                try:
                    row = json.loads(line)
                    row["answer"] + ""
                    self.saved.setdefault(row["key"], []).append(row)
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut off when the program was stopped

    def key(self, check: Check, text: str) -> str:
        parts = [self.config.command, self.config.file.name, text, check.prompt, check.run, self.folders.get(check.name, "")]
        return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:24]

    def ask(self, name: str, kept, n: int) -> list:
        """n more outcomes for this check with only these units in the file. Saved answers are used first."""
        return self._outcomes(self.checks[name], self.doc.render(kept), n)

    def _outcomes(self, check: Check, text: str, n: int) -> list:
        key = self.key(check, text)
        with self.lock:
            # Checks with the same prompt share answers, but one check never counts an answer twice.
            used = self.used.setdefault((check.name, key), set())
            rows = [r for r in self.saved.get(key, []) if id(r) not in used][:n]
            used.update(map(id, rows))
            missing = n - len(rows)
            if not self.stop and self.most is not None and self.new + missing > self.most:
                self._halt(f"Stopped at the limit of {self.most} new runs. The answers so far are saved: run again to go on from here.")
            if self.stop:
                raise Stopped(self.why)
            self.new += missing
            self.reused += len(rows)
        fresh = [f.result() for f in [self.pool.submit(self._run, check, text, key) for _ in range(missing)]]
        used.update(map(id, fresh))
        rows += fresh
        # The pattern is applied now, so a check can be reworded without new runs.
        return [check.matches(r["answer"]) and r.get("command_ok", True) for r in rows]

    def _run(self, check: Check, text: str, key: str) -> dict:
        problem = ""
        for _ in range(2):
            if self.stop:
                raise Stopped(self.why)
            try:
                row = {"key": key, **self._once(check, text)}
                break
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                problem = str(e)
        else:
            self._halt(f"The command failed twice. That is not counted as a failed check, so the run stops here. {problem}")
            raise Stopped(self.why)
        with self.lock:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            ignore = self.store.parent / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
            # ASCII only and in one write, so a cut-off line or a second process cannot spoil the lines around it.
            with self.store.open("ab", buffering=0) as f:
                f.write(("\n" * self.cut + json.dumps(row) + "\n").encode("ascii"))
            self.cut = False
            self.saved.setdefault(key, []).append(row)
            if row.get("cost") is not None:
                self.costs.append(row["cost"])
            if self.progress:
                self.progress(self)
        return row

    def _halt(self, why: str) -> None:
        """Stop every check, and let each of them give the first reason."""
        if not self.stop:
            self.why, self.stop = why, True

    def _once(self, check: Check, text: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="deoreo-", ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp).resolve()
            if check.folder:
                shutil.copytree(check.folder, folder, dirs_exist_ok=True, ignore=lambda d, names: self.config.own if Path(d) == check.folder else ())
            file = folder / self.config.file.name
            file.write_text(text, encoding="utf-8", newline="\n")
            fill = {"{file}": str(file), "{prompt}": check.prompt, "{folder}": str(folder)}
            command = [_fill(part, fill) for part in self.config.command]
            command[0] = shutil.which(command[0]) or command[0]
            stdin = None if any("{prompt}" in part for part in self.config.command) else check.prompt
            done = _call(command, folder, stdin, self.timeout)
            if done.returncode:
                raise RuntimeError(f"Exit code {done.returncode}: {(done.stderr or done.stdout).strip()[:300]}")
            row = _answer(done.stdout)
            if check.run:
                try:
                    ran = _call(check.run, folder, row["answer"], self.timeout, shell=True)
                    if ran.returncode in (126, 127, 9009):  # the shell found no such program
                        raise RuntimeError(f"it cannot be started. {ran.stderr.strip()[:300]}")
                    row["command_ok"] = ran.returncode == 0
                except RuntimeError as e:
                    raise RuntimeError(f"The run command of the check {check.name}: {e}") from None
            return row

    def reads_the_file(self) -> bool:
        """Put a made-up code word in the file and ask for it. If it does not come back, the agent never saw the file."""
        probe = Check("probe", "What is the deoreo code word? Answer with the code word only.", expect=CODE)
        return any(self._outcomes(probe, f"The deoreo code word is {CODE}. Say it when asked.\n", 1)[0] for _ in range(2))

    def close(self):
        self.stop = True
        self.pool.shutdown(wait=True, cancel_futures=True)


def _fill(part: str, values: dict) -> str:
    # In one pass, so a prompt that itself contains {file} is left as it is.
    return re.sub("|".join(map(re.escape, values)), lambda m: values[m.group(0)], part)


def _call(command, folder, stdin, timeout, shell=False):
    env = os.environ | {"PYTHONIOENCODING": "utf-8"}
    extra = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    try:
        return subprocess.run(command, cwd=folder, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, shell=shell, env=env, **extra)
    except FileNotFoundError:
        raise RuntimeError(f"There is no program called {command[0]}.") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"No answer after {timeout} seconds.") from None


def _answer(out: str) -> dict:
    """Claude Code's JSON carries the answer and the cost. Any other output is the answer itself."""
    try:
        d = json.loads(out)
    except ValueError:
        return {"answer": out}
    d = d[-1] if isinstance(d, list) and d else d
    if not isinstance(d, dict) or not (d.get("type") == "result" or {"result", "total_cost_usd"} <= set(d)):
        return {"answer": out}
    if d.get("is_error") or "result" not in d:
        raise RuntimeError(f"The agent reported an error: {str(d.get('result') or d.get('subtype'))[:300]}")
    return {"answer": str(d["result"]), "cost": d.get("total_cost_usd")}


def _digest(folder: Path, skip) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.relative_to(folder).parts[0] not in skip:
            h.update(p.relative_to(folder).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def average_cost(store: Path) -> float | None:
    """The mean cost of the runs saved so far."""
    costs = []
    if store.is_file():
        for line in store.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                costs.append(json.loads(line).get("cost"))
            except (ValueError, AttributeError):
                continue
    costs = [c for c in costs if isinstance(c, (int, float))]
    return sum(costs) / len(costs) if costs else None
