"""Read deoreo.toml: the instruction file, the agent command and the checks."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FILE = "deoreo.toml"
AGENT = [
    "claude", "-p", "--model", "haiku", "--append-system-prompt-file", "{file}", "--setting-sources=", "--tools=",
    "--strict-mcp-config", "--no-session-persistence", "--output-format", "json",
]  # fmt: skip
TOP = {"file", "agent", "keep", "check"}
KEYS = {"name", "prompt", "expect", "reject", "run", "about", "folder"}

SAMPLE = """# Checks for deoreo. file and folder are relative to this file.
file = {file}

# Units that contain one of these words are tested but never proposed for removal.
keep = []

[agent]
# {{file}} becomes the path of the shortened instruction file. The prompt goes to standard input,
# or into the command where you write {{prompt}}. Use the model you really work with: the results are about that model.
# It is started in an empty folder, so give the full path of a script of your own.
command = [{command}]

# A check is one prompt and what a good answer looks like. Regular expressions, case is ignored.
# expect: the answer must match. reject: it must not match.
# run: a shell command that gets the answer on standard input, in the agent's folder. Exit code 0 passes.
#      Give the full path of a script of your own.
# about: words that stand in the lines this check is about. Without it deoreo guesses.
# folder: files to copy into the agent's empty folder first.

[[check]]
name = "example, replace me"
prompt = "Write a commit message for a fixed typo in the README. Answer with the message only."
expect = "^docs: "
about = ["commit"]
"""


class ConfigError(ValueError):
    """The settings cannot be used. The message says what to change."""


@dataclass
class Check:
    name: str
    prompt: str
    expect: str = ""
    reject: str = ""
    run: str = ""
    about: list = field(default_factory=list)
    folder: Path | None = None

    def matches(self, answer: str) -> bool:
        flags = re.I | re.M
        return (not self.expect or bool(re.search(self.expect, answer, flags))) and not (self.reject and re.search(self.reject, answer, flags))


@dataclass
class Config:
    path: Path
    file: Path
    command: list
    keep: list
    checks: list

    @property
    def shorter(self) -> Path:
        return self.file.with_name(f"{self.file.stem}.shorter{self.file.suffix}")

    @property
    def diff(self) -> Path:
        return self.file.with_name(f"{self.file.stem}.shorter.diff")

    @property
    def own(self) -> set:
        """Names that never go into the agent's folder from a check's folder: the file is written there anew, the rest is our output."""
        return {".deoreo", self.file.name, self.shorter.name, self.diff.name}


def _strings(d: dict, key: str, where: str) -> list:
    v = d.get(key, [])
    v = [v] if isinstance(v, str) else v
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise ConfigError(f"{where}: {key} must be a string or a list of strings.")
    return v


def read_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise ConfigError(f"{path} is not UTF-8 text.") from None
    except (FileNotFoundError, IsADirectoryError, PermissionError) as e:
        raise ConfigError(f"Cannot read {path}: {e.strerror}.") from None


def load(path: Path) -> Config:
    if not path.is_file():
        raise ConfigError(f"There is no {path}. Start with: deoreo init CLAUDE.md")
    try:
        data = tomllib.loads(read_text(path))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None
    if unknown := set(data) - TOP:
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))}. Known: {', '.join(sorted(TOP))}.")
    if not isinstance(data.get("file"), str):
        raise ConfigError(f'{path}: add the instruction file, such as file = "CLAUDE.md"')
    agent = data.get("agent", {})
    command = agent.get("command", AGENT) if isinstance(agent, dict) else None
    if isinstance(agent, dict) and (unknown := set(agent) - {"command"}):
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))} under [agent]. Known: command.")
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise ConfigError(f"{path}: command under [agent] must be a list of strings.")
    raw = data.get("check", [])
    if not isinstance(raw, list) or not raw or not all(isinstance(c, dict) for c in raw):
        raise ConfigError(f"{path}: add at least one [[check]] with a prompt and expect, reject or run.")
    checks, names = [], set()
    for n, c in enumerate(raw, 1):
        where = f"{path}, check {n}"
        if unknown := set(c) - KEYS:
            raise ConfigError(f"{where}: unknown setting {', '.join(sorted(unknown))}. Known: {', '.join(sorted(KEYS))}.")
        for key in ("name", "prompt", "expect", "reject", "run", "folder"):
            if not isinstance(c.get(key, ""), str):
                raise ConfigError(f"{where}: {key} must be a string.")
        if not c.get("prompt", "").strip():
            raise ConfigError(f"{where}: prompt is missing.")
        if not (c.get("expect") or c.get("reject") or c.get("run")):
            raise ConfigError(f"{where}: say what passes, with expect, reject or run.")
        for key in ("expect", "reject"):
            try:
                re.compile(c.get(key, ""))
            except re.error as e:
                raise ConfigError(f"{where}: {key} is not a valid regular expression: {e}") from None
        name = c.get("name") or f"check {n}"
        if name in names:
            raise ConfigError(f"{where}: the name {name} is used twice.")
        names.add(name)
        folder = path.parent / c["folder"] if c.get("folder") else None
        if folder and not folder.is_dir():
            raise ConfigError(f"{where}: there is no folder {folder}.")
        checks.append(Check(name, c["prompt"], c.get("expect", ""), c.get("reject", ""), c.get("run", ""), _strings(c, "about", where), folder))
    return Config(path, path.parent / data["file"], command, _strings(data, "keep", str(path)), checks)


COMMON = set(
    "the and for with that this your you are not but use from have has was were will would should must never always when what which who how why can could may any all each "
    "every only one two into onto out over under about after before then than them they their there here its it's don't dont does doing done make makes made write answer "
    "please give want need new file files code short".split()
)


def words(text: str) -> set:
    found = re.findall(r"[a-z][a-z0-9_]{2,}|[\uac00-\ud7a3]{2,}", text.lower())
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in found} - COMMON


def contains(text: str, phrase: str) -> bool:
    """A phrase is found across a line break too."""
    return " ".join(phrase.lower().split()) in " ".join(text.lower().split())


def mentions(text: str, phrase: str) -> bool:
    """Like contains, but from the start of a word, and up to three letters only as a whole word: PR is not in print."""
    phrase = " ".join(phrase.lower().split())
    start = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", phrase) else ""
    end = r"s?(?![a-z0-9])" if re.fullmatch(r"[a-z0-9]{1,3}", phrase) else ""
    return bool(re.search(start + re.escape(phrase) + end, " ".join(text.lower().split())))


def coverage(units: list, checks: list) -> dict:
    """Which units each check seems to be about: by its about words, otherwise by words it shares with the unit."""
    out = {}
    for c in checks:
        if c.about:
            out[c.name] = [u.id for u in units if any(mentions(u.text, a) for a in c.about)]
        else:
            mine = words(" ".join([c.name, c.prompt, re.sub(r"\\[a-zA-Z]", " ", c.expect + " " + c.reject)]))
            out[c.name] = [u.id for u in units if mine & words(u.text)]
    return out
