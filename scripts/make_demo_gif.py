"""Make the short README GIF from the frames that ``record_demo.py`` kept.

Usage::

    python scripts/record_demo.py --frames demo-frames      # records the video and keeps frames
    python scripts/make_demo_gif.py demo-frames --out docs/demo.gif

Needs Pillow (``python -m pip install pillow``); it is not a dependency of AccessAgent itself.
The GIF shows the same recording as the video, much faster: the form, the live progress,
the results and the report, in about 20 seconds.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from demo_timeline import Frame, Segment, build_schedule, fit_segments

ROOT = Path(__file__).resolve().parents[1]
GIF_FPS = 5
GIF_WIDTH = 760
# Target length of each part of the recording in the GIF (seconds): form, scan, results+report.
TARGETS = [4.0, 5.0, 12.0]
MAX_BYTES = 5_000_000


def make_gif(frames_dir: Path, out: Path, width: int = GIF_WIDTH, fps: int = GIF_FPS) -> int:
    """Write the GIF and return its size in bytes."""
    from PIL import Image

    timeline = json.loads((frames_dir / "timeline.json").read_text(encoding="utf-8"))
    frames = [Frame(**f) for f in timeline["frames"]]
    segments = fit_segments([Segment(**s) for s in timeline["segments"]], TARGETS)
    schedule = build_schedule(frames, segments, fps)

    images = []
    durations: list[int] = []
    last: int | None = None
    for index in schedule:
        if index == last:
            durations[-1] += 1000 // fps
            continue
        last = index
        with Image.open(frames_dir / frames[index].file) as source:
            height = round(source.height * width / source.width)
            small = source.convert("RGB").resize((width, height), Image.LANCZOS)
        images.append(small.quantize(colors=128, method=Image.MEDIANCUT, dither=Image.NONE))
        durations.append(1000 // fps)
    durations[-1] += 2000  # hold the last frame before the GIF loops
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(
        out,
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=1,
    )
    return out.stat().st_size


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("frames", type=Path, help="Folder with the frames and timeline.json.")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "demo.gif")
    parser.add_argument("--width", type=int, default=GIF_WIDTH)
    args = parser.parse_args()
    size = make_gif(args.frames, args.out, args.width)
    print(f"GIF: {args.out} ({size / 1_000_000:.1f} MB)")
    if size > MAX_BYTES:
        print("Larger than 5 MB: try a smaller --width.")


if __name__ == "__main__":
    main()
