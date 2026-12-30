"""Make hidden characters visible before a person reads untrusted text.

Some characters change what a line looks like without appearing in it: terminal
control codes, zero-width characters and marks that reverse the reading order. A
person approving an action must see the text that will be used, so each of these is
shown as its code point, such as ‹U+202E›. Ordinary accents, scripts and emoji are
left alone.
"""

from __future__ import annotations

import re

_HIDDEN = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b\u200e\u200f\u2028\u2029\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]"
    # Joiners are part of some scripts and emoji, so they count as hidden only beside plain ASCII.
    "|(?<=[\x00-\x7f])[\u200c\u200d]|[\u200c\u200d](?=[\x00-\x7f])"
)


def visible_text(text: str) -> str:
    return _HIDDEN.sub(lambda match: f"‹U+{ord(match.group()):04X}›", text.replace("\r\n", "\n"))
