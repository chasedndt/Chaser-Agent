"""The look, measured: every colour you read is clear in every theme, and the rules for controls and side panels hold."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

CONSOLE = Path(__file__).resolve().parents[1] / "src" / "chaser_agent" / "console"
LOOK = (CONSOLE / "look.css").read_text(encoding="utf-8")
SCRIPT = (CONSOLE / "look.js").read_text(encoding="utf-8")
SEEDS = ("bg", "raise", "text", "accent", "on", "warm")
SIGNALS = ("source", "memory", "live", "ask", "stop")
THEMES = re.findall(r"^\s*\['([a-z-]+)', '[^']+', (true|false),|, \['([a-z-]+)', '[^']+', (true|false),", SCRIPT, re.MULTILINE)
THEMES = [(a or c, (b or d) == "true") for a, b, c, d in THEMES]


def values(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6})", block))


def blocks(selector: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", LOOK, flags=re.DOTALL)):
        if head.strip() == selector:
            found.update(values(body))
    return found


FRAME = '.left'
HUD = 'body:not([data-level="full"]) .top'  # every size but the full one stands in the scene itself
LIGHT_SIGNALS = {name: value for name, value in blocks(":root").items() if name in (*SIGNALS, "ask-fill")}
DARK_SIGNALS = blocks(':root[data-ground="dark"], .left, .scene, body:not([data-level="full"]) .top')


def grounds() -> list[tuple[str, dict[str, str]]]:
    made = []
    for theme, dark in THEMES:
        own = blocks(f':root[data-theme="{theme}"]') if theme != "grove" else {}
        made.append((f"{theme} canvas", {**blocks(":root"), **LIGHT_SIGNALS, **(DARK_SIGNALS if dark else {}), **own}))
        frame = blocks(f':root[data-theme="{theme}"] {FRAME}') if theme != "grove" else {}
        made.append((f"{theme} frame", {**blocks(FRAME), **DARK_SIGNALS, **(own if theme == "grove-night" else {}), **frame}))
        light_in_it = {"accent": found for heads, found in re.findall(r"^([^{\n]+) \{ --accent: (#[0-9a-f]{6}); \}", LOOK, re.M) if f':root[data-theme="{theme}"] :is(.scene, {HUD})' in heads}
        made.append((f"{theme} scene", {**DARK_SIGNALS, **blocks(f".scene, {HUD}"), **light_in_it}))
    return made


def linear(colour: str) -> list[float]:
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]


def light(rgb: list[float]) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def contrast(one: list[float], two: list[float]) -> float:
    a, b = sorted((light(one), light(two)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def mix(one: str, share: float, two: str) -> list[float]:
    """color-mix(in oklab, one share, two), as the page does it."""
    def lab(rgb: list[float]) -> list[float]:
        r, g, b = rgb
        l, m, s = ((0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3), (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3), (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3))
        return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s, 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s, 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s]

    a, b = lab(linear(one)), lab(linear(two))
    L, A, B = (x * share + y * (1 - share) for x, y in zip(a, b))
    l, m, s = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3, (L - 0.1055613458 * A - 0.0638541728 * B) ** 3, (L - 0.0894841775 * A - 1.2914855480 * B) ** 3
    return [max(0.0, min(1.0, v)) for v in (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)]


def test_there_are_light_and_dark_themes_and_none_is_navy() -> None:
    names = [name for name, _dark in THEMES]
    assert len(names) == len(set(names)) == 7
    assert ".pending, .offer.care { --mute: var(--soft); }" in LOOK
    assert {dark for _name, dark in THEMES} == {True, False}
    for name, colours in grounds():
        red, green, blue = (int(colours["bg"][i:i + 2], 16) for i in (1, 3, 5))
        assert not (blue > red * 1.6 and blue > green * 1.25 and blue < 90), f"{name} is navy"


@pytest.mark.parametrize("name, colours", grounds(), ids=[name for name, _ in grounds()])
def test_every_colour_you_read_is_clear(name: str, colours: dict[str, str]) -> None:
    assert set((*SEEDS, *SIGNALS)) <= set(colours)
    weak = []
    for ground, behind in (("bg", linear(colours["bg"])), ("raise", linear(colours["raise"])), ("wash", mix(colours["accent"], 0.07, colours["bg"])), ("active", mix(colours["accent"], 0.19, colours["bg"]))):
        words = {"text": linear(colours["text"])}
        if ground != "active":
            words["mute"] = mix(colours["text"], 0.72, colours["bg"])
            words["accent"] = linear(colours["accent"])
        if ground in ("bg", "wash") or (ground == "raise" and name.endswith("scene")):
            words.update({signal: linear(colours[signal]) for signal in SIGNALS})
        weak += [f"{word} on {ground}: {contrast(value, behind):.2f}" for word, value in words.items() if contrast(value, behind) < 4.5]
    if name.endswith("canvas"):  # a request, a sensitive question and a suggestion each have a ground of their own
        for ground, seed, share, words in (("ask", "ask-fill", 0.24, ("text",)), ("care", "ask-fill", 0.20, ("text", "accent", "ask")), ("offer", "memory", 0.13, ("text", "memory", "live"))):
            behind = mix(colours[seed], share, colours["raise"])
            for word in (*words, "mute"):
                value = mix(colours["text"], 0.72 if ground == "offer" else 0.88, colours["bg"]) if word == "mute" else linear(colours[word])
                if contrast(value, behind) < 4.5:
                    weak.append(f"{word} on {ground}: {contrast(value, behind):.2f}")
    filled = contrast(linear(colours["on"]), linear(colours["accent"]))
    if filled < 4.5:
        weak.append(f"the filled button: {filled:.2f}")
    assert not weak, f"{name}: {weak}"


def test_a_yes_can_always_be_read() -> None:
    for fill in re.findall(r"--ask-fill: (#[0-9a-f]{6})", LOOK):
        assert contrast(linear("#2c1700"), linear(fill)) >= 4.5


def test_side_panels_have_personal_commands_sizes_and_keys() -> None:
    assert "const LEFT = { min: 176, max: 360, rail: 64" in SCRIPT
    assert "x < 36" in SCRIPT and "x < 128" in SCRIPT
    for wanted in ("'separator'", "aria-valuenow", "dblclick", "ArrowLeft", "setPointerCapture", "'\\\\'", "=== 'b'", "=== 'j'"):
        assert wanted in SCRIPT, wanted


def test_controls_are_words_and_pictures_with_one_filled_button() -> None:
    sheets = "\n".join((CONSOLE / name).read_text(encoding="utf-8") for name in ("look.css", "app.css", "panel.css", "overlay.css"))
    sheets = re.sub(r"/\*.*?\*/", "", sheets, flags=re.DOTALL)
    for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", sheets):
        if re.search(r"\.(link|control|tab|ghost|tool|fold|danger)\b", head) and "::" not in head:
            assert "background" not in body and "border:" not in body and "border-radius" not in body, head.strip()


def test_every_picture_the_page_asks_for_is_there() -> None:
    page = (CONSOLE / "index.html").read_text(encoding="utf-8")
    drawn = set(re.findall(r'<symbol id="i-([a-z]+)"', page))
    asked = set(re.findall(r'href="#i-([a-z]+)"', page))
    for name in ("app.js", "panel.js", "overlay.js", "voice.js", "point.js"):
        script = (CONSOLE / name).read_text(encoding="utf-8")
        asked |= set(re.findall(r"icon\('([a-z]+)'\)", script))
    asked |= set(re.findall(r"\['[a-z]+', '[A-Z][a-z]+', '([a-z]+)'\]", (CONSOLE / "app.js").read_text(encoding="utf-8")))
    assert asked <= drawn, asked - drawn


def test_a_record_row_cannot_pick_up_a_buttons_colour() -> None:
    """A row's status is data. As a class, "yes" turned the row for a person's yes into an amber bar."""
    panel = (CONSOLE / "panel.js").read_text(encoding="utf-8")
    assert "button('log', ''" in panel and "log ${row" not in panel
