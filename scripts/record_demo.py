"""Record the demo video of the web app scanning the local seeded test site.

Usage (from the repository root, with the project's virtual environment)::

    python scripts/record_demo.py --out site/media/demo.mp4

The script starts the seeded test site (``benchmark/site``) and the web app on 127.0.0.1, uses
Playwright to fill in the form, start a scan, show the live progress, the results and the HTML
report, and records the screen through the Chrome DevTools screencast. The frames are then
encoded to MP4 (H.264) by the browser itself (``MediaRecorder``), so no ffmpeg is needed.

Only our own local test site is scanned. The scan uses the LLM if a key is configured in
``.env``; answers already in the LLM cache are reused, so a second recording costs few calls.

The frames and their timing are kept in ``--frames`` (default: a new temporary folder), so
that ``scripts/make_demo_gif.py`` can make the README GIF from the same recording.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from demo_timeline import Frame, Segment, build_schedule
from playwright.async_api import Page, async_playwright

from accessagent.browser import launch_browser
from accessagent.config import get_settings

ROOT = Path(__file__).resolve().parents[1]
SITE_DIR = ROOT / "benchmark" / "site"
WIDTH, HEIGHT = 1280, 720
OUTPUT_FPS = 12
MAX_VIDEO_SECONDS = 110.0


def free_port() -> int:
    """Return a free TCP port on 127.0.0.1."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, timeout: float = 60.0) -> None:
    """Wait until something accepts connections on 127.0.0.1:port."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.25)
    raise RuntimeError(f"nothing is listening on port {port}")


@contextmanager
def background(cmd: list[str], env: dict[str, str] | None = None):
    """Run a command in the background for the duration of the block."""
    # Fixed commands built in this script from sys.executable, never from user input.
    proc = subprocess.Popen(  # noqa: S603
        cmd, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT
    )
    try:
        yield proc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


async def pause(seconds: float) -> None:
    """Hold still so viewers can read the screen."""
    await asyncio.sleep(seconds)


async def smooth_scroll(page: Page, pixels: int, steps: int = 30, delay: float = 0.05) -> None:
    """Scroll down gradually so the video does not jump."""
    for _ in range(steps):
        await page.mouse.wheel(0, pixels / steps)
        await asyncio.sleep(delay)


async def record(
    app_url: str, site_url: str, frames_dir: Path
) -> tuple[list[Frame], list[Segment]]:
    """Drive the web app and capture screencast frames. Returns frames and playback segments."""
    settings = get_settings()
    frames: list[Frame] = []
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, settings)
        context = await browser.new_context(viewport={"width": WIDTH, "height": HEIGHT})
        page = await context.new_page()
        cdp = await context.new_cdp_session(page)

        async def on_frame(event: dict) -> None:
            name = f"{len(frames):05d}.jpg"
            (frames_dir / name).write_bytes(base64.b64decode(event["data"]))
            frames.append(Frame(name, time.monotonic()))
            await cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

        cdp.on("Page.screencastFrame", lambda e: asyncio.ensure_future(on_frame(e)))
        await page.goto(app_url)
        await cdp.send(
            "Page.startScreencast",
            {"format": "jpeg", "quality": 82, "maxWidth": WIDTH, "maxHeight": HEIGHT},
        )
        t0 = time.monotonic()
        await pause(2.0)
        await page.click("#url")
        await page.keyboard.type(site_url, delay=60)
        await page.fill("#max-pages", "")
        await page.keyboard.type("4", delay=100)
        await pause(1.5)
        await page.click("button[type=submit]")
        t_scan = time.monotonic()
        await page.click("#view-scan details summary")  # show the live step list
        await page.wait_for_selector("#scan-result a[href$='report.html']", timeout=900_000)
        t_done = time.monotonic()
        await pause(3.0)
        await smooth_scroll(page, 700)
        await pause(3.0)
        await smooth_scroll(page, 900)
        await pause(3.0)
        await page.click("#scan-result a[href$='report.html']")
        await page.wait_for_load_state("load")
        await pause(3.0)
        for _ in range(4):
            await smooth_scroll(page, 650)
            await pause(2.0)
        t_end = time.monotonic()
        await cdp.send("Page.stopScreencast")
        await browser.close()

    # Real-time parts at 1x; the scan itself is sped up to fit the time budget.
    fixed = (t_scan + 4 - t0) + (t_end - t_done + 2)
    scan_span = max(t_done - 2 - (t_scan + 4), 0.1)
    budget = max(MAX_VIDEO_SECONDS - fixed, 15.0)
    speed = max(1.0, scan_span / budget)
    segments = [
        Segment(t0, t_scan + 4, 1.0),
        Segment(t_scan + 4, t_done - 2, speed),
        Segment(t_done - 2, t_end, 1.0),
    ]
    print(f"Recorded {len(frames)} frames; scan {scan_span:.0f} s shown at {speed:.1f}x speed")
    return frames, segments


ENCODER_JS = """
async ({ images, schedule, fps, width, height, bitrate }) => {
  const canvas = document.createElement('canvas');
  canvas.width = width; canvas.height = height;
  document.body.append(canvas);
  const ctx = canvas.getContext('2d');
  const bitmaps = [];
  for (const src of images) {
    const blob = await (await fetch(src)).blob();
    bitmaps.push(await createImageBitmap(blob));
  }
  const draw = (i) => {
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(bitmaps[i], 0, 0, width, height);
  };
  draw(schedule[0]);
  const stream = canvas.captureStream(fps);
  const recorder = new MediaRecorder(stream, {
    mimeType: 'video/mp4;codecs=avc1.42E01E', videoBitsPerSecond: bitrate });
  const chunks = [];
  recorder.ondataavailable = (e) => chunks.push(e.data);
  const stopped = new Promise((resolve) => { recorder.onstop = resolve; });
  recorder.start(1000);
  const start = performance.now();
  for (let k = 0; k < schedule.length; k++) {
    draw(schedule[k]);
    const due = start + ((k + 1) * 1000) / fps;
    await new Promise((r) => setTimeout(r, Math.max(0, due - performance.now())));
  }
  recorder.stop();
  await stopped;
  const blob = new Blob(chunks, { type: 'video/mp4' });
  const buffer = new Uint8Array(await blob.arrayBuffer());
  let binary = '';
  for (let i = 0; i < buffer.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, buffer.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}
"""


async def encode_mp4(
    frames_dir: Path, frames: list[Frame], schedule: list[int], bitrate: int
) -> bytes:
    """Encode the scheduled frames to MP4 with the browser's MediaRecorder (takes real time)."""
    used = sorted(set(schedule))
    remap = {index: n for n, index in enumerate(used)}
    images = [
        "data:image/jpeg;base64,"
        + base64.b64encode((frames_dir / frames[i].file).read_bytes()).decode()
        for i in used
    ]
    settings = get_settings()
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, settings)
        page = await browser.new_page()
        await page.set_content("<!DOCTYPE html><title>encoder</title><body></body>")
        data = await page.evaluate(
            ENCODER_JS,
            {
                "images": images,
                "schedule": [remap[i] for i in schedule],
                "fps": OUTPUT_FPS,
                "width": WIDTH,
                "height": HEIGHT,
                "bitrate": bitrate,
            },
        )
        await browser.close()
    return base64.b64decode(data)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "site" / "media" / "demo.mp4")
    parser.add_argument("--frames", type=Path, default=None, help="Keep frames in this folder.")
    parser.add_argument("--bitrate", type=int, default=450_000, help="Video bits per second.")
    args = parser.parse_args()

    frames_dir = args.frames or Path(tempfile.mkdtemp(prefix="accessagent-demo-"))
    frames_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(tempfile.mkdtemp(prefix="accessagent-demo-data-"))
    site_port, app_port = free_port(), free_port()
    env = dict(os.environ)
    env["DATABASE_PATH"] = str(data_dir / "demo.db")
    env["DATA_DIR"] = str(data_dir / "scans")
    python = sys.executable
    site_cmd = [
        python,
        "-m",
        "http.server",
        str(site_port),
        "--bind",
        "127.0.0.1",
        "--directory",
        str(SITE_DIR),
    ]
    app_cmd = [python, "-m", "accessagent", "serve", "--port", str(app_port), "--allow-localhost"]

    with background(site_cmd), background(app_cmd, env=env):
        wait_for_port(site_port)
        wait_for_port(app_port)
        frames, segments = asyncio.run(
            record(
                f"http://127.0.0.1:{app_port}/",
                f"http://127.0.0.1:{site_port}/index.html",
                frames_dir,
            )
        )

    schedule = build_schedule(frames, segments, OUTPUT_FPS)
    timeline = {
        "frames": [vars(f) for f in frames],
        "segments": [vars(s) for s in segments],
        "fps": OUTPUT_FPS,
    }
    (frames_dir / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
    print(f"Encoding {len(schedule) / OUTPUT_FPS:.0f} s of video (this takes as long as the video)")
    video = asyncio.run(encode_mp4(frames_dir, frames, schedule, args.bitrate))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(video)
    size_mb = args.out.stat().st_size / 1_000_000
    print(f"Video: {args.out} ({size_mb:.1f} MB); frames and timeline: {frames_dir}")


if __name__ == "__main__":
    main()
