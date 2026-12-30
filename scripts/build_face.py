"""Cut the released Chaser pictures into the layers the window moves: the body, the head with a blank visor, and each state's symbol.

Every pixel comes from brand/chaser-agent/releases/motion-v1.1.0. Nothing is drawn here: the head is lifted off, what was
behind it is filled from the pixels beside it, and each symbol is lifted off its own visor. Moving the layers then costs the
graphics card a transform, where playing the film cost a video decoder.

    python scripts/build_face.py            write src/chaser_agent/console/face/*.webp
    python scripts/build_face.py --sheet X  also write a picture of the result, put back together, to look at

Needs Pillow and numpy. The window doesn't: it only loads what this wrote.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "brand" / "chaser-agent" / "releases" / "motion-v1.1.0"
OUT = ROOT / "src" / "chaser_agent" / "console" / "face"
STATES = ("dormant", "tracking", "compiling", "uncertain", "contradiction", "awaiting-approval", "approved", "correction", "blocked", "complete")
# Measured on dormant.png, 720 x 720. The underside of the head where the neck meets it. Everywhere else its own light gives the edge.
CHIN = [(338, 279.5), (352, 281.5), (383, 285.5), (415, 286.5), (436, 285)]
NECK = (346, 422)  # its left and right edge under the chin
VISOR = (246, 124, 426, 244)  # everything of it, with its frame. Symbols are cut to this box, so the page places them all the same way


def light(pixels: np.ndarray) -> np.ndarray:
    return pixels[..., :3].mean(axis=2)


def soft(mask: np.ndarray, blur: float) -> np.ndarray:
    return np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(blur))).astype(float) / 255


def head_mask(pixels: np.ndarray) -> np.ndarray:
    """The head's outline: lit against the dark behind it, down to its chin. Filled across, because the visor is as dark as the room."""
    lit = light(pixels) > 9
    lit[290:] = False
    lit[:, :225] = lit[:, 530:] = False
    for column in range(CHIN[0][0], CHIN[-1][0] + 1):
        lit[int(round(np.interp(column, *zip(*CHIN)))) + 1:, column] = False
    mask = np.zeros((720, 720))
    for row in range(720):
        across = np.flatnonzero(lit[row])
        if len(across) > 6:
            mask[row, across[0]: across[-1] + 1] = 1
    for column in range(CHIN[0][0], CHIN[-1][0] + 1):
        mask[int(round(np.interp(column, *zip(*CHIN)))) + 1:, column] = 0
    return mask


def without_head(pixels: np.ndarray) -> np.ndarray:
    """The body alone. Behind the head is the dark of the room, and the neck carries on a little way up under it."""
    plate = pixels.copy()
    room = (pixels[:, 40:110].mean(axis=1) + pixels[:, 620:690].mean(axis=1)) / 2  # clear of the cards and the cord
    left, right = NECK
    for row in range(293):
        if row < 286:
            plate[row, 225:535] = room[row]
        else:
            plate[row, 225:left - 16] = plate[row, right + 14:535] = room[row]
    for row in range(262, 293):
        source, inset = 293 + (293 - row) // 2, max(0, (293 - row) // 4)
        plate[row, left + inset: right - inset] = pixels[source, left + inset: right - inset] * (0.55 + 0.45 * max(0, row - 262) / 31)
    seam = np.asarray(Image.fromarray(plate.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))).astype(float)
    near = np.zeros((720, 720))
    near[255:294, 325:440] = 1
    near = soft(near, 1.5)[..., None]
    return plate * (1 - near) + seam * near


def glass(base: np.ndarray) -> np.ndarray:
    """Only the dark glass, well clear of its frame: row by row, from the middle out."""
    left, top, right, bottom = VISOR
    dark = light(blank(base))[top:bottom, left:right] < 24
    inside = np.zeros(dark.shape)
    middle = dark.shape[1] // 2
    for row in range(dark.shape[0]):
        if dark[row, middle]:
            edges = np.flatnonzero(~dark[row])
            inside[row, edges[edges < middle].max(initial=-1) + 1: edges[edges > middle].min(initial=dark.shape[1])] = 1
    return (soft(inside, 5) > 0.93).astype(float)


def offset(pixels: np.ndarray, base: np.ndarray) -> tuple[int, int]:
    """How far this state's head sits from the resting one, found on the frame of the visor."""
    a, b = light(pixels), light(base)
    left, top, right, bottom = VISOR
    edge = np.ones((bottom - top, right - left), bool)
    edge[16:-16, 16:-18] = False  # the glass itself differs from state to state
    want = b[top:bottom, left:right][edge]
    def wrong(dx: int, dy: int) -> float:
        return float(np.abs(a[top + dy: bottom + dy, left + dx: right + dx][edge] - want).mean())

    _, dx, dy = min((wrong(dx, dy), dx, dy) for dx in range(-12, 13, 3) for dy in range(-6, 7, 3))
    return min((wrong(x, y), x, y) for x in range(dx - 2, dx + 3) for y in range(dy - 2, dy + 3))[1:]


def blank(pixels: np.ndarray) -> np.ndarray:
    """The visor with nothing on it: the resting dash is filled from the glass above and below."""
    left, top, right, bottom = 312, 172, 352, 194
    ramp = np.linspace(0, 1, bottom - top)[:, None, None]
    pixels = pixels.copy()
    pixels[top:bottom, left:right] = pixels[top - 2, left:right][None] * (1 - ramp) + pixels[bottom + 1, left:right][None] * ramp
    return pixels


def symbol(pixels: np.ndarray, base: np.ndarray, inside: np.ndarray) -> Image.Image:
    dx, dy = offset(pixels, base)
    left, top, right, bottom = VISOR
    cut = pixels[top + dy: bottom + dy, left + dx: right + dx]
    alpha = np.clip((light(cut) - 22) / 90, 0, 1) * soft(inside, 1)
    # Its edge is mixed with the glass behind it. The colour there comes from the lit pixels beside it, so no dark rim is carried along.
    weight = alpha ** 3
    near = np.asarray(Image.fromarray((weight * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(2.2))).astype(float)
    colour = np.dstack([np.asarray(Image.fromarray((cut[..., one] * weight).astype(np.uint8)).filter(ImageFilter.GaussianBlur(2.2))).astype(float) for one in range(3)])
    colour = 255 * colour / np.maximum(near, 1)[..., None]
    return Image.fromarray(np.dstack([colour.clip(0, 255), alpha * 255]).astype(np.uint8), "RGBA")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sheet", help="where to write a picture of the layers put back together")
    chosen = parser.parse_args()
    pictures = {name: np.asarray(Image.open(RELEASE / f"{name}.png").convert("RGB")).astype(float) for name in STATES}
    base = pictures["dormant"]
    mask = head_mask(base)
    OUT.mkdir(parents=True, exist_ok=True)
    body = Image.fromarray(without_head(base).clip(0, 255).astype(np.uint8), "RGB")
    head = Image.fromarray(np.dstack([blank(base), soft(mask, 0.8) * 255]).clip(0, 255).astype(np.uint8), "RGBA")
    body.save(OUT / "body.webp", quality=90, method=6)
    head.save(OUT / "head.webp", quality=92, method=6, exact=False)
    inside = glass(base)
    symbols = {name: symbol(pixels, base, inside) for name, pixels in pictures.items()}
    for name, picture in symbols.items():
        picture.save(OUT / f"{name}.webp", quality=92, method=6)
    if chosen.sheet:
        sheet = Image.new("RGB", (5 * 300, 3 * 260))
        for place, (name, angle) in enumerate([*((name, 0) for name in STATES), ("tracking", -5), ("tracking", 5), ("complete", 4)]):
            whole = head.copy()
            whole.alpha_composite(symbols[name], VISOR[:2])
            whole = whole.rotate(angle, Image.BICUBIC, center=(385, 282))
            made = body.convert("RGBA")
            made.alpha_composite(whole)
            sheet.paste(made.convert("RGB").crop((230, 60, 530, 320)), ((place % 5) * 300, (place // 5) * 260))
        body.crop((230, 60, 530, 320)).save(Path(chosen.sheet).with_name("body-alone.png"))
        sheet.paste(body.crop((230, 60, 530, 320)), (3 * 300, 2 * 260))
        sheet.save(chosen.sheet)
    print(", ".join(f"{path.name} {path.stat().st_size // 1024} KB" for path in sorted(OUT.glob("*.webp"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
