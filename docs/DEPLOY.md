# Publishing AccessAgent (GitHub, GitHub Pages, self-hosting with Docker)

AccessAgent is published in two parts:

- **The code** on GitHub: https://github.com/xhamadi/accessagent
- **A static showcase** on GitHub Pages: https://xhamadi.github.io/accessagent. It shows what
  AccessAgent does, example reports, the benchmark and the security design. It is plain HTML
  and CSS from the `site/` folder; it does not run scans.

The scanner itself runs on your own computer (see the README) or in Docker on a server you
control (section 4). There is no free public hosting of the web app: it drives a real browser
and calls an LLM, and free Docker hosting (for example Hugging Face Docker Spaces) now needs a
paid plan.

Commands are for PowerShell in `D:\Projects\AccessAgent`.

---

## 0. Before you push

1. Make sure the working tree is clean and the tests pass:

   ```powershell
   git status
   .\.venv\Scripts\python.exe -m pytest
   .\.venv\Scripts\python.exe -m ruff check .
   ```

2. Scan every tracked file for secrets (the same check CI runs). It must print nothing:

   ```powershell
   .\.venv\Scripts\python.exe scripts\check_secrets.py @(git ls-files)
   ```

   If it reports anything, stop and remove it from the history before pushing.

3. Confirm that `.env` is not tracked. This must print nothing:

   ```powershell
   git ls-files .env
   ```

---

## 1. GitHub repository (done)

The public repository exists and `main` is pushed. The `CI` workflow runs five jobs on every
push: Ruff, Secret scan, Tests (with a real Chromium), Dependency audit and Docker image. CI
needs no secrets and never calls a real LLM.

Repository settings still to do:

- **Settings -> Security -> Private vulnerability reporting -> Enable.** `SECURITY.md` tells
  people to report problems this way.
- **About** (gear icon on the main page): a description, the website
  `https://xhamadi.github.io/accessagent`, and the topics `accessibility`, `wcag`, `a11y`,
  `llm`, `langgraph`, `playwright`.

---

## 2. Turn on GitHub Pages (once)

1. **Settings -> Pages -> Build and deployment -> Source: GitHub Actions.**
2. Push `main`. The `Pages` workflow (`.github/workflows/pages.yml`) uploads `site/` and
   publishes it. It runs only when something in `site/` or the workflow changes, and it can be
   started by hand under **Actions -> Pages -> Run workflow**.
3. After a minute, open https://xhamadi.github.io/accessagent and check every page and the two
   example reports.

The workflow has no secrets and no build step; it publishes exactly the files in `site/`.

---

## 3. Update the showcase

Preview it locally before pushing:

```powershell
.\.venv\Scripts\python.exe -m http.server 8080 --bind 127.0.0.1 --directory site
```

Then open http://127.0.0.1:8080/.

**Example reports** (`site/reports/`) are standalone HTML reports of AccessAgent's own test
sites, never of real websites. To make them again (uses the LLM if a key is in `.env`):

```powershell
# terminal 1: the seeded benchmark site and the fixture site
.\.venv\Scripts\python.exe -m http.server 8770 --bind 127.0.0.1 --directory benchmark\site
.\.venv\Scripts\python.exe tests\fixtures\serve_site.py 8765
# terminal 2
.\.venv\Scripts\python.exe -m accessagent scan http://127.0.0.1:8770/ --allow-localhost --fix --max-pages 8 --out results\seeded\scan.json
.\.venv\Scripts\python.exe -m accessagent scan http://127.0.0.1:8765/ --allow-localhost --fix --max-pages 6 --out results\fixture\scan.json
```

Copy `results\seeded\scan.html` to `site\reports\seeded-site.html` and
`results\fixture\scan.html` to `site\reports\fixture-site.html`, and update the numbers in
`site\examples.html`.

**Demo video and GIF:**

```powershell
.\.venv\Scripts\python.exe scripts\record_demo.py --out site\media\demo.mp4 --frames demo-frames
python scripts\make_demo_gif.py demo-frames --out docs\demo.gif   # needs Pillow
```

`record_demo.py` starts the seeded test site and the web app on 127.0.0.1, drives the web app
with Playwright and encodes the MP4 in the browser itself (no ffmpeg needed). The video must
stay under 2 minutes; the GIF under 5 MB.

**Accessibility of the showcase:** after a change, scan it with AccessAgent (with the preview
server above running) and fix what it reports:

```powershell
.\.venv\Scripts\python.exe -m accessagent scan http://127.0.0.1:8080/ --allow-localhost --max-pages 10 --fix --out results\site\scan.json
```

---

## 4. Self-hosting the web app with Docker

The `Dockerfile` builds the full web app: Python 3.11, Playwright's Chromium, a non-root user
(UID 1000), port 7860 and a health check. The CI `Docker image` job builds and checks it on
every push.

```bash
docker build -t accessagent .
docker run -d --name accessagent -p 7860:7860 --env-file accessagent.env accessagent
```

`accessagent.env` holds your settings on the server, for example:

```
GEMINI_API_KEY=your-key
API_LLM_CALLS_PER_DAY=500
API_LLM_CALLS_PER_DAY_PER_IP=100
MAX_PAGES_PER_SCAN=3
```

Never put the key in the image or the repository. Without a key the app still works: scans use
axe-core and the keyboard agent only. All settings are documented in `.env.example`.

**Data:** scan history, reports and the LLM cache live under `/home/user/data` in the container.
Mount a volume there (`-v accessagent-data:/home/user/data`) to keep them across restarts. Old
scans expire after `API_KEEP_SCANS_DAYS`.

**Network:** AccessAgent's SSRF guard refuses private and internal addresses, but DNS rebinding
stays a residual risk (see `SECURITY.md`). On a public server, add egress firewall rules that
block private address ranges from the container as a second layer. Keep
`ALLOW_LOCALHOST=false` (the default).

### Check the proxy and per-IP settings

All per-visitor limits (scans per hour, queue, scan time, LLM share) count by client address.
Behind a reverse proxy (nginx, Caddy, a cloud load balancer) the app sees the proxy's address,
so with the default `TRUST_PROXY_HEADERS=false` **all visitors share one set of limits**. To fix
that, find out how many proxies add themselves to `X-Forwarded-For`, then trust exactly that
many.

1. Set `LOG_LEVEL=DEBUG` (temporarily) and restart the container.
2. Start one scan of `https://example.com/` from your browser.
3. In `docker logs accessagent`, find the line starting with `Client address check:`. It shows
   the socket address, the `X-Forwarded-For` entries and the key the limits used.
4. Look up your own public IP address. In the `X-Forwarded-For` list, count from the **end**:
   if your address is the last entry, the hop count is 1; second to last, 2; and so on.
5. Set `TRUST_PROXY_HEADERS=true` and `TRUSTED_PROXY_HOPS` to that number, and restart.
6. Repeat steps 2 and 3. The `limit key` must now be your own address (or, on IPv6, the /56
   network it belongs to). Try a second network too (for example a phone on mobile data): the
   two must get different keys.
7. Set `LOG_LEVEL=INFO` again (the debug lines contain visitor addresses).

**Why not just trust the header?** Everything before the trusted entries is written by the
visitor and can be faked. With too large a hop count, a visitor can choose their own key and
escape every limit; with too small a count, everyone shares the proxy's key. If you are unsure,
leave `TRUST_PROXY_HEADERS=false`: that is safe, only stricter.

### Check the deployment

- `/healthz` returns `{"status":"ok"}`.
- Scan a small site you know. The report opens and shows the vision findings (if the key is set).
- Try `http://127.0.0.1/` and `http://169.254.169.254/`: both must be refused with a short
  message that does not show any address.
- Start more scans than `API_SCANS_PER_HOUR_PER_IP` allows: the extra one is refused with
  HTTP 429.

---

## 5. Later updates

```powershell
git push origin main   # CI runs; Pages redeploys if site/ changed
```
