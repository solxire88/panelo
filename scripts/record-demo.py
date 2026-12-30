"""Record a walkthrough of the dashboards and the health app as a video (docs/images/demo.mp4).

Needs the stack running with data in it (`make demo`) and Playwright with a Chromium build:

    python3 scripts/record-demo.py                 # writes docs/images/demo.mp4
    python3 scripts/record-demo.py --gif           # also writes docs/images/demo.gif
    python3 scripts/record-demo.py --size 1280x720 --out /tmp/demo.mp4

Logins are read from secrets/ and typed in a separate, unrecorded browser context, so no password
appears in the video. The browser runs headless: the video shows the page only, not the address bar.
The cursor is drawn into the page, because Playwright's recordings do not include the real pointer.
"""

import argparse
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import Browser, Error, Page, Playwright, sync_playwright

ROOT = Path(__file__).resolve().parent.parent

CURSOR_JS = """
document.addEventListener('DOMContentLoaded', () => {
  const dot = document.createElement('div');
  dot.style.cssText = 'position:fixed;z-index:2147483647;width:20px;height:20px;border-radius:50%;'
    + 'background:rgba(0,115,107,.55);border:2px solid #fff;box-shadow:0 0 6px rgba(0,0,0,.4);'
    + 'pointer-events:none;transform:translate(-50%,-50%);left:-60px;top:-60px';
  document.body.appendChild(dot);
  document.addEventListener('mousemove', (e) => {
    dot.style.left = e.clientX + 'px';
    dot.style.top = e.clientY + 'px';
  }, true);
});
"""

SUPERSET_PAGES = ["product-scores", "jar-penalty", "fieldwork", "response-quality"]
HEALTH_PAGES = ["", "quality", "privacy"]


def secret(name: str) -> str:
    return (ROOT / "secrets" / name).read_text(encoding="utf-8").strip()


def pause(page: Page, seconds: float) -> None:
    page.wait_for_timeout(int(seconds * 1000))


def settle(page: Page) -> None:
    """Wait until the page and its charts have stopped loading."""
    page.wait_for_load_state("networkidle", timeout=60_000)
    page.wait_for_function(
        """() => !document.body.innerText.includes('Waiting on warehouse')
            && document.querySelectorAll('[data-test="loading-indicator"], .loading').length === 0
            && document.querySelectorAll('[data-test-chart-id]').length > 0""",
        timeout=90_000,
    )


def glide(page: Page, x: float, y: float) -> None:
    page.mouse.move(x, y, steps=25)


def scroll_through(page: Page, width: int, height: int, steps: int, dwell: float) -> None:
    """Scroll down in small steps, with the pointer over the content so the right pane scrolls."""
    glide(page, width * 0.55, height * 0.55)
    for _ in range(steps):
        page.mouse.wheel(0, height * 0.45)
        pause(page, dwell)


def launch(playwright: Playwright) -> Browser:
    """Playwright's own Chromium if it is installed for this version, else the system Google Chrome."""
    try:
        return playwright.chromium.launch()
    except Error:
        return playwright.chromium.launch(channel="chrome")


def login_superset(playwright: Playwright, base: str, size: dict[str, int]) -> dict:  # type: ignore[type-arg]
    """Log in once and warm the dashboards, outside the recording; return the session to reuse."""
    browser = launch(playwright)
    context = browser.new_context(viewport=size)
    page = context.new_page()
    page.goto(f"{base}/login/")
    page.fill("#username", "admin")
    page.fill("#password", secret("superset_admin_password"))
    page.click("[data-test=login-button]")
    page.wait_for_url("**/superset/welcome/**", timeout=60_000)
    for (
        slug
    ) in SUPERSET_PAGES:  # warm Superset's chart cache so the recording shows finished charts
        page.goto(f"{base}/superset/dashboard/{slug}/")
        settle(page)
    state = context.storage_state()
    browser.close()
    return state


def to_mp4(webm: Path, out: Path, gif: bool, cuts: list[tuple[float, float]]) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise SystemExit("ffmpeg is required to convert the recording")
    out.parent.mkdir(parents=True, exist_ok=True)
    # Drop the seconds where a page was still loading, so the video only shows finished screens.
    drop = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in cuts)
    cut = f"select='not({drop})',setpts=N/FRAME_RATE/TB," if cuts else ""
    # 1280 wide, 10 fps, high CRF: the repo's pre-commit hook refuses files over 500 KB
    keep = f"{cut}scale=1280:-2:flags=lanczos,fps=10"
    subprocess.run(  # noqa: S603
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(webm), "-vf", keep, "-c:v", "libx264", "-crf", "37",
         "-preset", "veryslow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(out)],
        check=True,
    )  # fmt: skip
    if gif:
        palette = out.with_suffix(".palette.png")
        filters = "fps=10,scale=960:-1:flags=lanczos"
        subprocess.run(  # noqa: S603
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(out),
                "-vf",
                f"{filters},palettegen",
                str(palette),
            ],
            check=True,
        )
        subprocess.run(  # noqa: S603
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(out), "-i", str(palette),
             "-lavfi", f"{filters}[x];[x][1:v]paletteuse", str(out.with_suffix(".gif"))],
            check=True,
        )  # fmt: skip
        palette.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--port", default="8080", help="Caddy port (default 8080)")
    parser.add_argument(
        "--size", default="1600x900", help="video size WIDTHxHEIGHT (default 1600x900)"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images" / "demo.mp4")
    parser.add_argument(
        "--gif", action="store_true", help="also write a smaller GIF next to the mp4"
    )
    args = parser.parse_args()

    width, height = (int(v) for v in args.size.lower().split("x"))
    size = {"width": width, "height": height}
    superset = f"http://superset.localhost:{args.port}"
    health = f"http://health.localhost:{args.port}"
    basic = {"username": "admin", "password": secret("caddy_basic_auth_password")}

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        state = login_superset(pw, superset, size)

        browser = launch(pw)
        context = browser.new_context(
            viewport=size,
            record_video_dir=tmp,
            record_video_size=size,
            storage_state=state,
            http_credentials={**basic, "origin": health},
        )
        context.add_init_script(CURSOR_JS)
        page = context.new_page()
        started = time.monotonic()
        cuts: list[tuple[float, float]] = []

        for slug in SUPERSET_PAGES:
            began = time.monotonic() - started
            page.goto(f"{superset}/superset/dashboard/{slug}/")
            settle(page)
            cuts.append((max(began - 0.1, 0), time.monotonic() - started))
            pause(page, 2.5)
            scroll_through(page, width, height, steps=3, dwell=1.3)
            glide(page, width * 0.4, height * 0.4)
            pause(page, 1.0)

        for path in HEALTH_PAGES:
            began = time.monotonic() - started
            page.goto(f"{health}/{path}")
            page.wait_for_load_state("networkidle")
            cuts.append((max(began - 0.1, 0), time.monotonic() - started))
            pause(page, 3.5)
            scroll_through(page, width, height, steps=1, dwell=1.2)

        video = page.video
        context.close()  # the video file is finished when the context closes
        browser.close()
        assert video is not None
        to_mp4(Path(video.path()), args.out, args.gif, cuts)

    print(f"wrote {args.out}" + (f" and {args.out.with_suffix('.gif')}" if args.gif else ""))


if __name__ == "__main__":
    main()
