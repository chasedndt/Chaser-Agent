"""What memory treats with care: subjects that need the person's consent, and things it never keeps.

Two lists, both plain patterns that run on this computer:

- SUBJECTS are the kinds of information UK and EU data protection law calls special category data (health,
  religion, politics and so on), plus gender identity. They're off until the person switches them on, or
  says yes to one memory.
- NEVER is refused whatever is switched on: passwords and keys, card and account numbers, government
  identity numbers, criminal records and immigration status.

Patterns miss things and sometimes catch too much. So the model that suggests a memory is also asked to say
when a subject is sensitive, either one is enough to hold it back, and the person sees every suggestion first.
"""

from __future__ import annotations

import re

SUBJECTS = {
    "health": "Health",
    "religion": "Religion or beliefs",
    "ethnicity": "Race or ethnic origin",
    "politics": "Politics",
    "sexuality": "Sex life or sexual orientation",
    "gender": "Gender identity",
    "union": "Trade union membership",
    "biometric": "Genetics or biometrics",
}
NEVER = {
    "secret": "Passwords, codes and keys",
    "money": "Card and bank account numbers",
    "identity": "Passport, licence and national insurance numbers",
    "criminal": "Criminal records",
    "immigration": "Immigration status",
}


def _any(*parts: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(parts) + r")", re.IGNORECASE)


_SUBJECT = {
    "health": _any(r"diagnos\w+", r"diabet\w+", r"asthma\w*", r"cancer\b", r"depression\b", r"anxiety\b", r"adhd\b", r"autis\w+", r"dyslexi\w+", r"medication\w*",
                   r"therap(?:y|ist)\b", r"pregnan\w+", r"allerg\w+", r"disabilit\w+", r"disabled (?:person|and|since)", r"illness\w*", r"surgery\b", r"mental health", r"epilep\w+",
                   r"migraine\w*", r"blood pressure", r"hiv\b", r"bipolar\b", r"chronic pain", r"my (?:doctor|gp|psychiatrist)\b", r"medical (?:condition|history)", r"health condition"),
    "religion": _any(r"christian\w*", r"muslim\w*", r"islam\w*", r"jewish\b", r"judaism\b", r"hindu\w*", r"sikh\w*", r"buddhis\w+", r"catholic\w*", r"atheis\w+", r"agnostic about god",
                     r"church\b", r"mosque\b", r"synagogue\b", r"ramadan\b", r"religio\w+", r"my faith\b", r"halal\b", r"kosher\b", r"quran\b", r"bible\b", r"prays?\b", r"praying\b"),
    "ethnicity": _any(r"ethnic\w*", r"mixed[- ]race", r"my race\b", r"racial\w*", r"(?:is|am|i'm|as an?) (?:black|white|asian|arab|latino|latina|hispanic|african|caribbean|roma)\b(?! (?:hat|label|box|paper|space|background))",
                      r"black british", r"(?:african|caribbean|asian|arab) heritage"),
    "politics": _any(r"votes? (?:for|labour|conservative|green|reform|democrat|republican)", r"(?:labour|conservative|green|democratic|republican) party", r"political (?:view|opinion|belief|party)\w*",
                     r"left[- ]wing", r"right[- ]wing", r"my politics"),
    "sexuality": _any(r"gay\b", r"lesbian\b", r"bisexual\w*", r"sexual orientation", r"sex life", r"sexuality\b", r"queer\b"),
    "gender": _any(r"gender identity", r"transgender\w*", r"trans (?:man|woman|person)\b", r"non-?binary (?:person|and)", r"(?:is|am|i'm) non-?binary"),
    "union": _any(r"trade union\w*", r"union (?:member|rep)\w*", r"member of (?:unite|unison|the gmb)\b"),
    "biometric": _any(r"dna (?:test|result)\w*", r"genetic (?:test|condition|result)\w*", r"genome\b"),
}
_NEVER = {
    "secret": re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{12,}|\b(?:password|passcode|passphrase|pin(?: code| number)?|recovery (?:code|phrase)|seed phrase|api key)\b\s*(?:is|are|:|=)\s*\S+", re.IGNORECASE),
    "money": re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}\b|\bsort code\b.{0,12}\d{2}[- ]?\d{2}[- ]?\d{2}|\b(?:bank )?account (?:number|no\.?)\b.{0,12}\d{6,}|\bcvv\b", re.IGNORECASE),
    "identity": re.compile(r"\b[A-Z]{2} ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b|\b\d{3}-\d{2}-\d{4}\b|\b(?:passport|driving licen[cs]e|national insurance|social security|nhs)\b(?: (?:number|no\.?))?\D{0,12}[A-Z]{0,5}\d{5,}", re.IGNORECASE),
    "criminal": _any(r"criminal (?:record|conviction)\w*", r"convicted of", r"conviction for", r"on probation (?:for|after)", r"on parole", r"arrested for", r"spent \w+ (?:years|months) in (?:prison|jail)"),
    "immigration": _any(r"immigration status", r"asylum seeker", r"refugee status", r"undocumented (?:immigrant|migrant|worker)", r"indefinite leave", r"leave to remain", r"visa (?:status|expires|runs out|sponsor\w*)"),
}
_DIGITS = re.compile(r"(?:\d[ -]?){13,19}")


def _is_card(text: str) -> bool:
    """A 13 to 19 digit run whose last digit checks out, which is how every payment card is numbered (Luhn)."""
    for found in _DIGITS.finditer(text):
        digits = [int(char) for char in found.group() if char.isdigit()]
        total = sum(digit if place % 2 == 0 else digit * 2 - 9 * (digit > 4) for place, digit in enumerate(reversed(digits)))
        if len(digits) >= 13 and total % 10 == 0:
            return True
    return False


def never(text: str) -> str:
    """Why this can never be kept, in the person's words, or nothing."""
    if _is_card(text):
        return NEVER["money"]
    return next((NEVER[name] for name, pattern in _NEVER.items() if pattern.search(text)), "")


def subjects(text: str, said: str = "") -> list[str]:
    """The sensitive subjects a memory touches. `said` is what the model called it, if anything."""
    found = [name for name, pattern in _SUBJECT.items() if pattern.search(text)]
    if said in SUBJECTS and said not in found:
        found.append(said)
    return found


def names(found: list[str]) -> str:
    """"health", or "health and religion or beliefs", for a sentence."""
    words = [SUBJECTS[name].lower() for name in found if name in SUBJECTS]
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)
