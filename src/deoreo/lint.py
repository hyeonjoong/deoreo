"""Problems that can be seen without running an agent. Simple patterns: each finding is a line to look at."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from urllib.parse import unquote

from .units import Document, tokens

NOT = re.compile(r"\b(?:never|do not|don't|avoid|must not|should not|no longer)\b|\uae08\uc9c0|\ud558\uc9c0 (?:\ub9d0|\uc54a|\ub9c8)|\uc9c0 \ub9d0 \uac83|\uc9c0 \uc54a\ub294\ub2e4", re.I)
STANCE = re.compile(r"\b(?:never|do|not|don't|avoid|must|should|always|no|longer|please|the|a|an|to|in|of|for|and|or|is|are|be|it|with|use|using|on)\b", re.I)
VAGUE = re.compile(
    r"\b(?:be careful|as appropriate|when appropriate|if appropriate|where possible|if possible|as needed|if necessary|best practices?|clean code|high[- ]quality|good code|"
    r"properly|be thoughtful|use (?:good|your best) judge?ment|be smart|think carefully|do your best)\b"
    r"|\uc801\uc808\ud788|\uc801\uc808\ud55c|\uae54\ub054\ud558\uac8c|\uac00\ub2a5\ud558\uba74|\ud544\uc694\ud558\uba74|\ud544\uc694 \uc2dc|\uc2e0\uc911\ud558\uac8c|\uc54c\uc544\uc11c|\ucda9\ubd84\ud788",
    re.I,
)
ANSWER = r"\b(?:answer|reply|replies|respond|responses?|talk|speak)\b|\ub2f5\ubcc0|\ub300\ub2f5|\uc751\ub2f5"
OPPOSITES = [
    # subject, one side, the other side, what both lines must talk about
    ("tabs or spaces", r"\b(?:use|with|prefer) tabs\b|\btabs for indent", r"\b(?:use|with|prefer) (?:\w+ )?spaces\b|\bspaces for indent", ""),
    ("single or double quotes", r"\bsingle quotes\b", r"\bdouble quotes\b", ""),
    ("the language to answer in", r"\b(?:in|use) korean\b|\ud55c\uad6d\uc5b4\ub85c", r"\b(?:in|use) english\b|\uc601\uc5b4\ub85c", ANSWER),
    ("npm, yarn, pnpm or bun", r"\buse npm\b", r"\buse (?:yarn|pnpm|bun)\b", ""),
]
# Two rules that name different languages do not disagree. Go is only the language with a capital letter and not in "Go to".
LANGUAGE = re.compile(
    r"\b(?:python|py|javascript|js|typescript|ts|jsx|tsx|java|kotlin|kt|swift|rust|rs|ruby|rb|php|golang|scala|dart|lua|sql|html|css|scss|json|yaml|yml|toml|markdown|md|bash|shell|sh|makefiles?)\b"
    r"|\bc(?:\+\+|#)|(?-i:\bGo\b)(?! (?:to|through|over|back|ahead|on|with|for)\b)",
    re.I,
)
SAME = {"py": "python", "js": "javascript", "ts": "typescript", "kt": "kotlin", "rs": "rust", "rb": "ruby", "golang": "go", "yml": "yaml", "md": "markdown", "bash": "shell", "sh": "shell", "makefiles": "makefile"}
SHELL = {"bash", "sh", "shell", "zsh", "console"}
BUILTIN = set("cd echo export source . set unset if then else fi for do done while case esac function return exit read test [ [[ { } ( ) eval exec trap wait alias true false pwd time !".split())
BUILTIN |= set("local declare let shift break continue command type builtin pushd popd".split())
# Folders that a build makes, so they are missing in a fresh clone.
MADE = {"node_modules", "dist", "build", "out", "target", "coverage", "venv", ".venv", ".next", ".cache", "__pycache__", "tmp"}


def lint(text: str, folder: Path) -> list:
    """(line, kind, message) for each finding, in file order."""
    doc = Document(text)
    found = _pairs(doc) + _paths(doc, folder) + _commands(text, folder)
    for u in doc.units:
        prose = _prose(u.text)
        if m := VAGUE.search(prose):
            found.append((u.start + prose[: m.start()].count("\n"), "vague", f'"{m.group(0)}" gives the agent nothing to check itself against.'))
    return sorted(set(found))


def sizes(text: str) -> list:
    """(section, units, tokens) in file order. The first level of headings below the title is used."""
    doc = Document(text)
    rows: dict = {}
    for u in doc.units:
        parts = u.section.split(" > ")
        name = parts[1] if len(parts) > 1 else parts[0] or "(before the first heading)"
        n, t = rows.get(name, (0, 0))
        rows[name] = (n + 1, t + tokens(u.text))
    return [(name, n, t) for name, (n, t) in rows.items()]


def _prose(text: str) -> str:
    """The text with code taken out and line numbers kept."""
    return re.sub(r"`[^`\n]*`", "``", _unfenced(text))


def _unfenced(text: str) -> str:
    return re.sub(r"(?ms)^[ \t]*(`{3,}(?![^`\n]*`)|~{3,}).*?(?:^[ \t]*\1|\Z)", lambda m: "\n" * m.group(0).count("\n"), text)


def _words(text: str, stance: bool) -> set:
    text = _whole(text.lower())
    if not stance:
        text = STANCE.sub(" ", NOT.sub(" ", text))
    return {w.rstrip("_./-") for w in re.findall(r"[a-z0-9_./-]+|[\uac00-\ud7a3]+", text)} - {""}


def _whole(text: str) -> str:
    """1,000 as 1000."""
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)


def _languages(unit) -> set:
    """The programming languages a rule is for: those it names, otherwise those of the nearest heading that names one."""
    for text in (unit.text, *reversed(unit.section.split(" > "))):
        if found := {m.lower() for m in LANGUAGE.findall(text)}:
            return {SAME.get(w, w) for w in found}
    return set()


def _alike(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _pairs(doc: Document) -> list:
    out, units = [], doc.units
    full, bare = [_words(u.text, True) for u in units], [_words(u.text, False) for u in units]
    plain, numbers = [_plain(w) for w in full], [_numbers(u.text) for u in units]
    negative = [bool(NOT.search(_prose(u.text))) for u in units]
    languages = [_languages(u) for u in units]

    def apart(i, j):
        return languages[i] and languages[j] and not languages[i] & languages[j]

    for j, b in enumerate(units):
        for i in range(j):
            a = units[i]
            if apart(i, j) and full[i] != full[j]:
                continue
            if negative[i] != negative[j] and len(bare[i]) >= 2 and len(bare[j]) >= 2 and _alike(bare[i], bare[j]) >= 0.6:
                out.append((b.start, "contradiction", f"line {a.start} says nearly the same with the opposite sign."))
            elif len(full[i]) >= 4 and numbers[i] != numbers[j] and _alike(plain[i], plain[j]) >= 0.8:
                out.append((b.start, "contradiction", f"line {a.start} says the same with a different number."))
            elif min(len(full[i]), len(full[j])) >= 3 and _alike(full[i], full[j]) >= 0.8:
                out.append((b.start, "duplicate", f"line {a.start} says nearly the same."))
    for what, one, two, topic in OPPOSITES:
        some = [(i, u) for i, u in enumerate(units) if re.search(topic, u.text, re.I) and not NOT.search(u.text)]
        # A line that names both sides, such as "tabs, not spaces", takes a side by itself and is skipped.
        left = [(i, u) for i, u in some if re.search(one, u.text, re.I) and not re.search(two, u.text, re.I)]
        right = [(i, u) for i, u in some if re.search(two, u.text, re.I) and not re.search(one, u.text, re.I)]
        if pair := next(((a, b) for i, a in left for j, b in right if not apart(i, j)), None):
            first, second = sorted(u.start for u in pair)
            out.append((second, "contradiction", f"line {first} disagrees about {what}."))
    return out


def _numbers(text: str) -> list:
    return re.findall(r"\d+(?:\.\d+)?", _whole(re.sub(r"^\s*\d+[.)]\s", "", text)))


def _plain(found: set) -> set:
    return {w for w in found if not re.fullmatch(r"[\d.]+", w)}


def _paths(doc: Document, folder: Path) -> list:
    out, places = [], [folder]
    # A file in .claude/ or in a package often gives paths from the top of the repository.
    if top := next((p for p in (folder, *folder.parents) if (p / ".git").exists()), None):
        places = [p for p in (folder, *folder.parents) if p == top or top in p.parents]
    for u in doc.units:
        for n, line in enumerate(_unfenced(u.text).splitlines()):
            for quoted, link in re.findall(r"`([^`\n]+)`|\]\(([^)\s]+)\)", line):
                p = (quoted or unquote(link)).split("#")[0].strip()
                p = re.sub(r":\d+(?:-\d+)?$", "", p).removeprefix("@")
                if not _is_path(p, bool(link)) or MADE & set(p.split("/")):
                    continue
                if p.endswith("/") and re.search(r"\b(?:branch|prefix)|\ube0c\ub79c\uce58|\uc811\ub450", line, re.I):
                    continue  # feature/ in a line about branch names
                try:
                    there = Path(p).expanduser().exists() if p.startswith("~") else any((place / p).exists() for place in places)
                except (OSError, RuntimeError):
                    continue
                if not there:
                    out.append((u.start + n, "dead path", f"{p} does not exist."))
    return out


def _is_path(p: str, link: bool) -> bool:
    if not p or (not link and re.search(r"\s", p)) or re.search(r"[*?<>{}|$=\"'(),;\[\]\\]|\.\.\.|://|^mailto:|^-|YYYY|/$^", p) or p.startswith(("/", "@")):
        return False
    if link or p.startswith(("./", "../", "~/")):
        return True
    # A word with a slash can be a branch, a package or "and/or". Only a file extension or a final slash settles it.
    return "/" in p and (p.endswith("/") or bool(re.search(r"\.[A-Za-z][A-Za-z0-9]{0,5}$", p)))


def _commands(text: str, folder: Path) -> list:
    out, language, lines, missing, heredoc = [], None, text.splitlines(), set(), None
    quote = False  # inside a quoted text of several lines, such as a commit message
    scripts, targets = _npm(folder), _make(folder)
    for n, line in enumerate(lines, 1):
        if m := re.match(r"\s*(?:`{3,}(?![^`\n]*`)|~{3,})\s*(\w*)", line):
            language, heredoc, quote = None if language is not None else m.group(1).lower(), None, False
            continue
        if heredoc:
            heredoc = None if line.strip() == heredoc else heredoc
            continue
        if language in SHELL:
            bare = re.sub(r'"[^"]*"', "", re.sub(r"\\.", "", line))  # a # inside quotes starts no comment
            odd = re.sub(r"(^|\s)#.*", "", bare).count('"') % 2
            inside, quote = quote, quote != bool(odd)
            if inside or language == "console" and not line.lstrip().startswith("$ "):
                continue  # the rest of a quoted text, or output
        if language is None:
            inline = re.findall(r"`([^`\n]+)`", line)
        elif language in SHELL:
            inline = [line.strip().removeprefix("$ ")]
        else:
            continue
        for c in inline:
            if m := re.match(r"(?:npm|pnpm|yarn|bun) run ([\w:.-]+)", c):
                if scripts is not None and m.group(1) not in scripts:
                    out.append((n, "dead command", f"package.json has no script {m.group(1)}."))
            elif (m := re.match(r"make ([\w.-]+)\s*$", c)) and targets is not None and m.group(1) not in targets:
                out.append((n, "dead command", f"Makefile has no target {m.group(1)}."))
        if language in SHELL and not (n > 1 and lines[n - 2].rstrip().endswith("\\")):
            first = re.match(r"(?:sudo\s+)?([A-Za-z][\w.+-]*)(?=\s|$)(?!\s*\()", inline[0])
            if m := re.search(r"<<-?\s*['\"]?(\w+)", line):
                heredoc = m.group(1)
            if first and first.group(1) not in BUILTIN | missing and not shutil.which(first.group(1)):
                missing.add(first.group(1))
                out.append((n, "dead command", f"{first.group(1)} is not installed on this machine."))
    return out


def _npm(folder: Path):
    try:
        found = json.loads((folder / "package.json").read_text(encoding="utf-8")).get("scripts", {})
        return set(found)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _make(folder: Path):
    try:
        text = (folder / "Makefile").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    if re.search(r"^-?include\s|^[^\t#]*%[^:]*:", text, re.M):
        return None  # targets may come from elsewhere
    return {t for m in re.findall(r"^([^\s:#=][^:#=]*):(?!=)", text, re.M) for t in m.split()}
