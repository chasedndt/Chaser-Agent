"""Which heading a memory goes under, worked out on this computer when nobody has said.

A model that suggests a memory also suggests its heading, and the person can rename any of them. These rules are
for the rest: what the person types themselves, and memories kept before there were headings.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_TITLE = 60
# About you and How you like things have a few steady headings, so they read as a profile rather than a heading each.
SHELVES = {
    "about": (
        ("Work", "work job role freelance freelancer company client clients business career engineer developer designer founder manager team employer"),
        ("Studies", "study studying university course module degree student lecture exam college school"),
        ("People", "partner wife husband son daughter brother sister mother father family friend colleague"),
        ("Places and time", "live living based london city country timezone home office travel morning evening"),
    ),
    "preference": (
        ("Answers and writing", "answer answers write writing short long tone plain english words wording sentence bullet summary explain format spelling emoji"),
        ("Tools and setup", "use uses editor browser windows linux python terminal framework language app tool tools code library"),
        ("When to do things", "morning evening weekday weekend friday monday time schedule remind before after deadline"),
    ),
}
SPARE = {"about": "More about you", "preference": "Other preferences"}
_OPENING = re.compile(
    r"^(?:(?:i|i'm|i am|we|we're|my|our|the|a|an|is|are|was|has|have|he|she|they|always|usually|please|prefers?|likes?|wants?|needs?|works? (?:as|at|on|for|in)|working on|"
    r"building|builds?|making|makes?|running|runs?|uses?|using|developing|develops?|writing|planning|launching|called|named)\s+)+", re.IGNORECASE)
_CLAUSE = re.compile(r"[,;:.(]\s|\s(?:with|because|so that|which|that|when|while|and it|hosted|using|for launch|for the|by the|is|are|was|has|needs|must|go(?:es)?|comes?|launch(?:es|ed)?|happens?)\s", re.IGNORECASE)


def tidy_title(text: str) -> str:
    value = " ".join(str(text or "").split()).strip(" .,:;-#*")
    return value[:MAX_TITLE].rstrip() if value else ""


def heading(text: str) -> str:
    """A short heading out of the memory's own words: "Building chaseintech.com with Astro" gives "Chaseintech.com"."""
    whole = " ".join(text.split())
    rest = _OPENING.sub("", whole) or whole
    first = _CLAUSE.split(rest, maxsplit=1)[0].strip(" .,:;-") or rest
    cut = first.split()[:5]
    while len(cut) > 1 and cut[-1].lower() in {"a", "an", "the", "of", "in", "on", "for", "to", "and", "is", "are", "at", "by", "go", "out"}:
        cut.pop()
    title = tidy_title(" ".join(cut))
    return title[:1].upper() + title[1:]


def place(kind: str, bag: set[str], text: str, known: Iterable[tuple[str, set[str], set[str]]]) -> str:
    """The heading for a new memory. `known` is (title, words in the title, words in its memories) for this kind."""
    if kind in SHELVES:
        scored = [(len(bag & set(words.split())), title) for title, words in SHELVES[kind]]
        best = max(scored, key=lambda row: row[0])
        return best[1] if best[0] else SPARE[kind]
    best_title, best_score = "", 0.0
    for title, title_words, inside in known:
        score = 2.0 * len(bag & title_words) + len(bag & inside)
        if score > best_score:
            best_title, best_score = title, score
    # One word in common with a heading, or two with what's under it, is enough to belong there.
    return best_title if best_score >= 2 else heading(text)
