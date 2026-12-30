"""Split a Markdown instruction file into parts that can be taken away one by one."""

from __future__ import annotations

import re
from dataclasses import dataclass

HEADING = re.compile(r" {0,3}(#{1,6})\s+(.*)$")
BULLET = re.compile(r"( {0,3})(?:[-*+]|\d{1,9}[.)])\s+\S")
FENCE = re.compile(r"\s*(`{3,}(?![^`\n]*`)|~{3,})")  # ```x``` on one line opens nothing


@dataclass(frozen=True)
class Block:
    """A run of lines. kind is unit (can be removed), heading or lead (kept while something under it is kept) or fixed."""

    kind: str
    start: int
    end: int
    level: int = 0


@dataclass(frozen=True)
class Unit:
    id: int
    start: int  # first line, from 1
    text: str
    section: str

    @property
    def label(self) -> str:
        line = next((x for x in self.text.splitlines() if x.strip()), "")
        return re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line).strip()


def tokens(text: str) -> int:
    """A rough token count: one per four bytes. Real tokenizers differ."""
    return round(len(text.encode("utf-8")) / 4)


class Document:
    def __init__(self, text: str, by: str = "rule"):
        if by not in ("rule", "section"):
            raise ValueError(f"split must be rule or section, not {by}")
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.blocks = _blocks(self.lines)
        if by == "section":
            self.blocks = _sections(self.blocks)
        self.units: list[Unit] = []
        self._unit_of: dict[int, int] = {}  # block index to unit id
        path: list[tuple[int, str]] = []
        for i, b in enumerate(self.blocks):
            body = "".join(self.lines[b.start : b.end])
            if b.kind == "heading":
                path = [p for p in path if p[0] < b.level] + [(b.level, _title(self.lines[b.start]))]
            elif b.kind == "unit":
                uid = len(self.units) + 1
                self._unit_of[i] = uid
                self.units.append(Unit(uid, b.start + 1, body.rstrip(), " > ".join(p[1] for p in path)))

    @property
    def ids(self) -> list[int]:
        return [u.id for u in self.units]

    def render(self, keep) -> str:
        """The file with only these units. Headings and lead-in lines stay while something under them stays."""
        keep = set(keep)
        if keep >= set(self.ids):
            return self.text
        out = []
        for i, b in enumerate(self.blocks):
            if b.kind == "unit":
                wanted = self._unit_of[i] in keep
            elif b.kind == "fixed":
                wanted = True
            else:
                wanted = any(self._unit_of[j] in keep for j in self._under(i))
            if wanted:
                if out and b.start and not self.lines[b.start - 1].strip() and not out[-1].endswith("\n\n"):
                    out.append("\n")  # the blank line above went away with the unit before it
                out.append("".join(self.lines[b.start : b.end]))
        text = "".join(out).rstrip()
        return text + "\n" if text else ""

    def _under(self, i: int) -> list[int]:
        """Indexes of the unit blocks that belong to heading or lead i."""
        me, found = self.blocks[i], []
        for j in range(i + 1, len(self.blocks)):
            b = self.blocks[j]
            if b.kind == "heading" and (me.kind == "lead" or b.level <= me.level):
                break
            if me.kind == "lead" and (b.kind == "lead" or not BULLET.match(self.lines[b.start])):
                break
            if b.kind == "unit":
                found.append(j)
        return found


def _blocks(lines: list[str]) -> list[Block]:
    out: list[Block] = []
    i, n = 0, len(lines)
    if n and lines[0].strip() == "---":
        end = next((k for k in range(1, n) if lines[k].strip() in ("---", "...")), None)
        if end:
            i = _blank(lines, end + 1)
            out.append(Block("fixed", 0, i))
    while i < n:
        start = i
        if not lines[i].strip():
            i = _blank(lines, i)
            if out:
                out[-1] = Block(out[-1].kind, out[-1].start, i, out[-1].level)
            continue
        if h := HEADING.match(lines[i]):
            i = _blank(lines, i + 1)
            out.append(Block("heading", start, i, len(h.group(1))))
            continue
        if BULLET.match(lines[i]):
            i = _item(lines, i)
            out.append(Block("unit", start, i))
            continue
        code = bool(FENCE.match(lines[i]))
        i = _fence(lines, i) if code else _paragraph(lines, i)
        text = "".join(lines[start:i]).rstrip()
        after = _blank(lines, i)
        # A code block belongs to the paragraph right above it, which explains it.
        if code and out and out[-1].kind == "unit" and not BULLET.match(lines[out[-1].start]) and not FENCE.match(lines[out[-1].start]):
            out[-1] = Block("unit", out[-1].start, after)
        elif not code and text.endswith((":", "\uff1a")) and after < n and BULLET.match(lines[after]):
            out.append(Block("lead", start, after))
        else:
            out.append(Block("unit", start, after))
        i = after
    return out


def _title(line):
    title = HEADING.match(line).group(2).rstrip()
    bare = title.rstrip("#")
    return bare.rstrip() if bare != bare.rstrip() or not bare else title  # C# keeps its sign


def _depth(line):
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _blank(lines, i):
    while i < len(lines) and not lines[i].strip():
        i += 1
    return i


def _fence(lines, i):
    mark = FENCE.match(lines[i]).group(1)
    close = re.compile(r"\s*" + re.escape(mark[0]) + "{" + str(len(mark)) + r",}\s*$")
    i += 1
    while i < len(lines) and not close.match(lines[i]):
        i += 1
    return min(i + 1, len(lines))


def _paragraph(lines, i):
    i += 1
    while i < len(lines) and lines[i].strip() and not HEADING.match(lines[i]) and not BULLET.match(lines[i]) and not FENCE.match(lines[i]):
        i += 1
    return i


def _item(lines, i):
    """One list item with everything nested in it."""
    indent = len(BULLET.match(lines[i]).group(1))
    i += 1
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            j = _blank(lines, i)
            if j < len(lines) and _depth(lines[j]) >= indent + 2 and not HEADING.match(lines[j]):
                i = j
                continue
            return j
        depth = _depth(line)
        if FENCE.match(line):
            if depth <= indent:
                return i
            i = _fence(lines, i)
            continue
        if HEADING.match(line) or ((m := BULLET.match(line)) and len(m.group(1)) <= indent + 1):
            return i
        i += 1
    return i


def _sections(blocks: list[Block]) -> list[Block]:
    out: list[Block] = []
    for b in blocks:
        if b.kind in ("unit", "lead"):
            if out and out[-1].kind == "unit":
                out[-1] = Block("unit", out[-1].start, b.end)
            else:
                out.append(Block("unit", b.start, b.end))
        else:
            out.append(b)
    return out
