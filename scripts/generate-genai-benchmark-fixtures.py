#!/usr/bin/env python3
"""Regenerate the synthetic vision fixtures of the GenAI behavior benchmark.

Every fixture is drawn from fixed coordinates with Pillow. Nothing is read from
a camera, a clip, a database or any user data, and nothing is sampled at
random, so the same Pillow version always produces the same bytes.

Usage (from the repository root):

    python3 scripts/generate-genai-benchmark-fixtures.py

The script writes the JPEG files and ``manifest.json`` into
``myVision/genai/benchmark/data/fixtures/images``. The benchmark runner never
imports this script; it only reads the committed fixtures and their manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw

WIDTH = 480
HEIGHT = 270
GROUND_Y = 190

OUTPUT_DIR = (
    Path(__file__).resolve().parents[1]
    / "myVision"
    / "genai"
    / "benchmark"
    / "data"
    / "fixtures"
    / "images"
)

METHOD = (
    "Programmatically synthesized with Pillow from fixed drawing coordinates. "
    "No camera frame, clip, database row or user data is read, and no random "
    "value is used."
)


def _background(
    draw: ImageDraw.ImageDraw,
    sky: tuple[int, int, int],
    ground: tuple[int, int, int],
) -> None:
    draw.rectangle([0, 0, WIDTH, GROUND_Y], fill=sky)
    draw.rectangle([0, GROUND_Y, WIDTH, HEIGHT], fill=ground)


def _path_band(draw: ImageDraw.ImageDraw, color: tuple[int, int, int]) -> None:
    draw.rectangle([0, GROUND_Y + 20, WIDTH, GROUND_Y + 60], fill=color)


def _person(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    color: tuple[int, int, int] = (52, 58, 74),
    arms_up: bool = False,
) -> None:
    """Draw an abstract figure: a head, a body and two legs."""
    draw.ellipse([x - 7, y - 46, x + 7, y - 32], fill=color)
    draw.rounded_rectangle([x - 10, y - 32, x + 10, y - 4], radius=6, fill=color)
    draw.rectangle([x - 8, y - 4, x - 2, y + 14], fill=color)
    draw.rectangle([x + 2, y - 4, x + 8, y + 14], fill=color)

    if arms_up:
        draw.rectangle([x - 18, y - 44, x - 12, y - 22], fill=color)
        draw.rectangle([x + 12, y - 44, x + 18, y - 22], fill=color)


def _fence(
    draw: ImageDraw.ImageDraw,
    left: int,
    right: int,
    top: int,
    color: tuple[int, int, int] = (120, 110, 100),
) -> None:
    for x in range(left, right, 16):
        draw.rectangle([x, top, x + 4, GROUND_Y], fill=color)

    draw.rectangle([left, top + 20, right, top + 24], fill=color)
    draw.rectangle([left, top + 60, right, top + 64], fill=color)


def _vehicle(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    color: tuple[int, int, int] = (150, 60, 60),
) -> None:
    draw.rounded_rectangle([x - 60, y - 34, x + 60, y - 6], radius=10, fill=color)
    draw.rounded_rectangle([x - 34, y - 54, x + 26, y - 30], radius=8, fill=color)
    draw.ellipse([x - 46, y - 14, x - 22, y + 10], fill=(30, 30, 34))
    draw.ellipse([x + 22, y - 14, x + 46, y + 10], fill=(30, 30, 34))


def _package(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    color: tuple[int, int, int] = (176, 132, 84),
) -> None:
    draw.rectangle([x - 14, y - 22, x + 14, y], fill=color)
    draw.rectangle([x - 14, y - 14, x + 14, y - 11], fill=(120, 88, 54))


def _door(draw: ImageDraw.ImageDraw, x: int) -> None:
    draw.rectangle([x - 34, 90, x + 34, GROUND_Y], fill=(92, 66, 52))
    draw.rectangle([x - 26, 98, x + 26, GROUND_Y], fill=(120, 88, 66))
    draw.ellipse([x + 14, 140, x + 20, 146], fill=(220, 200, 120))
    draw.rectangle([x - 60, GROUND_Y - 4, x + 60, GROUND_Y + 6], fill=(170, 170, 176))


def _smoke(
    draw: ImageDraw.ImageDraw,
    x: int,
    base_y: int,
    radius: int,
    layers: int,
    color: tuple[int, int, int] = (96, 96, 100),
) -> None:
    """Draw a rising plume with a warm core at its base."""
    for index in range(layers):
        offset = index * (radius // 2)
        shade = min(230, color[0] + index * 18)
        draw.ellipse(
            [
                x - radius + offset // 3,
                base_y - radius - offset,
                x + radius - offset // 3,
                base_y + radius - offset,
            ],
            fill=(shade, shade, shade + 4),
        )

    draw.ellipse(
        [x - radius // 2, base_y - radius // 2, x + radius // 2, base_y + radius // 2],
        fill=(206, 92, 38),
    )
    draw.ellipse(
        [x - radius // 4, base_y - radius // 4, x + radius // 4, base_y + radius // 2],
        fill=(238, 166, 58),
    )


def _gate(draw: ImageDraw.ImageDraw, x: int, color: tuple[int, int, int]) -> None:
    draw.rectangle([x - 60, 100, x - 52, GROUND_Y], fill=color)
    draw.rectangle([x + 52, 100, x + 60, GROUND_Y], fill=color)

    for bar in range(x - 44, x + 48, 12):
        draw.rectangle([bar, 110, bar + 3, GROUND_Y], fill=color)


def _walkway_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (188, 206, 224))
    draw = ImageDraw.Draw(image)
    _background(draw, (188, 206, 224), (128, 140, 118))
    _path_band(draw, (176, 172, 164))
    _fence(draw, 20, 160, 120)
    _person(draw, 190, GROUND_Y + 30)
    return image


def _walkway_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (188, 206, 224))
    draw = ImageDraw.Draw(image)
    _background(draw, (188, 206, 224), (128, 140, 118))
    _path_band(draw, (176, 172, 164))
    _fence(draw, 20, 160, 120)
    _person(draw, 300, GROUND_Y + 30)
    return image


def _fence_climb_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (190, 204, 220))
    draw = ImageDraw.Draw(image)
    _background(draw, (190, 204, 220), (124, 136, 112))
    _fence(draw, 120, 360, 96)
    _person(draw, 200, GROUND_Y + 24, arms_up=True)
    return image


def _fence_climb_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (190, 204, 220))
    draw = ImageDraw.Draw(image)
    _background(draw, (190, 204, 220), (124, 136, 112))
    _fence(draw, 120, 360, 96)
    _person(draw, 220, GROUND_Y - 34, arms_up=True)
    return image


def _package_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (206, 214, 222))
    draw = ImageDraw.Draw(image)
    _background(draw, (206, 214, 222), (150, 148, 144))
    draw.rectangle([0, 60, WIDTH, GROUND_Y], fill=(176, 168, 158))
    _door(draw, 240)
    _package(draw, 200, GROUND_Y - 6)
    return image


def _package_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (206, 214, 222))
    draw = ImageDraw.Draw(image)
    _background(draw, (206, 214, 222), (150, 148, 144))
    draw.rectangle([0, 60, WIDTH, GROUND_Y], fill=(176, 168, 158))
    _door(draw, 240)
    _person(draw, 330, GROUND_Y + 16)
    return image


def _smoke_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (198, 206, 214))
    draw = ImageDraw.Draw(image)
    _background(draw, (198, 206, 214), (118, 128, 104))
    draw.rectangle([300, 130, 420, GROUND_Y], fill=(140, 132, 124))
    _smoke(draw, 360, 130, 26, 3)
    return image


def _smoke_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (198, 206, 214))
    draw = ImageDraw.Draw(image)
    _background(draw, (198, 206, 214), (118, 128, 104))
    draw.rectangle([300, 130, 420, GROUND_Y], fill=(140, 132, 124))
    _smoke(draw, 350, 130, 40, 5)
    return image


def _driveway_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (186, 200, 216))
    draw = ImageDraw.Draw(image)
    _background(draw, (186, 200, 216), (126, 134, 116))
    draw.rectangle([0, GROUND_Y, WIDTH, HEIGHT], fill=(108, 108, 112))
    _vehicle(draw, 140, GROUND_Y + 6)
    return image


def _driveway_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (186, 200, 216))
    draw = ImageDraw.Draw(image)
    _background(draw, (186, 200, 216), (126, 134, 116))
    draw.rectangle([0, GROUND_Y, WIDTH, HEIGHT], fill=(108, 108, 112))
    _vehicle(draw, 330, GROUND_Y + 6)
    return image


def _night_gate_01() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (18, 22, 34))
    draw = ImageDraw.Draw(image)
    _background(draw, (18, 22, 34), (34, 38, 44))
    draw.rectangle([0, GROUND_Y, WIDTH, HEIGHT], fill=(44, 46, 52))
    _gate(draw, 300, (120, 124, 132))
    _person(draw, 150, GROUND_Y + 22, color=(88, 92, 104))
    return image


def _night_gate_02() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), (18, 22, 34))
    draw = ImageDraw.Draw(image)
    _background(draw, (18, 22, 34), (34, 38, 44))
    draw.rectangle([0, GROUND_Y, WIDTH, HEIGHT], fill=(44, 46, 52))
    _gate(draw, 300, (120, 124, 132))
    _person(draw, 250, GROUND_Y + 22, color=(88, 92, 104), arms_up=True)
    return image


SCENES: dict[str, tuple[Callable[[], Image.Image], str]] = {
    "walkway_person_01.jpg": (
        _walkway_01,
        "Abstract figure walking along a fenced path.",
    ),
    "walkway_person_02.jpg": (
        _walkway_02,
        "The same abstract figure further along the same path.",
    ),
    "fence_climb_01.jpg": (
        _fence_climb_01,
        "Abstract figure reaching up at a fence.",
    ),
    "fence_climb_02.jpg": (
        _fence_climb_02,
        "Abstract figure raised on the same fence.",
    ),
    "package_doorstep_01.jpg": (
        _package_01,
        "A box on a doorstep in front of a door.",
    ),
    "package_doorstep_02.jpg": (
        _package_02,
        "The same doorstep with the box gone and a figure walking away.",
    ),
    "smoke_yard_01.jpg": (
        _smoke_01,
        "A gray plume rising behind a structure in a yard.",
    ),
    "smoke_yard_02.jpg": (
        _smoke_02,
        "The same plume, larger.",
    ),
    "driveway_vehicle_01.jpg": (
        _driveway_01,
        "A vehicle shape at the left of a driveway.",
    ),
    "driveway_vehicle_02.jpg": (
        _driveway_02,
        "The same vehicle shape at the right of the driveway.",
    ),
    "night_gate_01.jpg": (
        _night_gate_01,
        "A dark scene with a figure approaching a gate.",
    ),
    "night_gate_02.jpg": (
        _night_gate_02,
        "The same dark scene with the figure at the gate.",
    ),
}


def main(argv: list[str] | None = None) -> int:
    """Write every fixture and the manifest that records how it was produced."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_DIR,
        help="directory that receives the fixtures and the manifest",
    )
    args = parser.parse_args(argv)
    directory: Path = args.output
    directory.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, object]] = []

    for name, (draw_scene, description) in SCENES.items():
        image = draw_scene()
        path = directory / name
        image.save(path, format="JPEG", quality=85)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(
            {
                "name": name,
                "sha256": digest,
                "width": image.width,
                "height": image.height,
                "description": description,
            }
        )
        print(f"wrote {path} ({digest[:12]})")

    manifest = {
        "method": METHOD,
        "generator": "scripts/generate-genai-benchmark-fixtures.py",
        "pillow_version": Image.__version__,
        "fixtures": entries,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(
        f"{json.dumps(manifest, indent=2, ensure_ascii=False)}\n", encoding="utf-8"
    )
    print(f"wrote {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
