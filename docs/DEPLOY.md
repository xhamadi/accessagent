# Deploying AccessAgent (GitHub + Hugging Face Spaces)

This is a step-by-step checklist for publishing the code on GitHub and running the web app as a
free **Hugging Face Docker Space**. You need a GitHub account and a Hugging Face account. Docker is
**not** needed on your own computer: Hugging Face builds the image from the `Dockerfile`.

Commands are for PowerShell in `D:\Projects\AccessAgent`. The GitHub user is `xhamadi`; replace
`<hf-user>` with your Hugging Face user name once you have one.

---

## 0. Before you publish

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

4. GitHub links already point to `xhamadi/accessagent` (README badge, `pyproject.toml`, the
   crawler's user agent). The live-demo link in `README.md` is a TODO until the Space exists.
   If your own `.env` sets `USER_AGENT`, update the URL in it too (or delete that line).

---

## 1. Create the GitHub repository and push

1. On GitHub: **New repository** -> name `accessagent`, **Public**, and **do not** add a README,
   license or `.gitignore` (the project already has them).
2. Connect and push:

   ```powershell
   git remote add origin https://github.com/xhamadi/accessagent.git
   git push -u origin main
   ```

   Git asks you to sign in through the browser the first time.
3. Open the **Actions** tab. The `CI` workflow runs four jobs: Ruff, Secret scan, Tests (with a
   real Chromium; about 10 minutes) and Dependency audit. All four should turn green. CI needs no
   secrets and never calls a real LLM.
4. Repository settings:
   - **Settings -> Security -> Private vulnerability reporting -> Enable.** `SECURITY.md` tells
     people to report problems this way.
   - **About** (gear icon on the main page): add a description, the topics
     `accessibility`, `wcag`, `a11y`, `llm`, `langgraph`, `playwright`, and later the Space URL.

---

## 2. Create the Hugging Face Space

1. On Hugging Face: **New -> Space**.
   - Space name: `accessagent`
   - License: MIT
   - SDK: **Docker** -> **Blank** template
   - Hardware: **CPU basic (free)**
   - Visibility: Public
2. Hugging Face reads the Space settings from YAML at the top of the Space's `README.md`. Add
   this block at the very top of `README.md` (GitHub shows it as a small table, which is
   normal), then commit:

   ```yaml
   ---
   title: AccessAgent
   emoji: ♿
   colorFrom: blue
   colorTo: green
   sdk: docker
   app_port: 7860
   pinned: false
   license: mit
   short_description: AI accessibility auditor for WCAG 2.2 AA with verified fixes
   ---
   ```

3. Create a Hugging Face **access token** with *write* permission (Settings -> Access Tokens).
   Never paste it into a file in the project.
4. Push the same code to the Space:

   ```powershell
   git remote add space https://huggingface.co/spaces/<hf-user>/accessagent
   git push space main
   ```

   When git asks for a password, paste the access token (user name: your Hugging Face user).
   Hugging Face rejects binary files that are not stored with Git Xet/LFS. The repository has
   none today; if you add `docs/demo.gif`, keep it on GitHub only or follow the Hugging Face
   instructions for binary files.
5. The Space page shows **Building**, then **Running**. The first build takes several minutes
   (it downloads Chromium). Build output is under **Logs -> Build**.

---

## 3. Add the Gemini key as a Space secret

The key is never in the image or the repository. In the Space: **Settings -> Variables and
secrets**.

1. **New secret**: name `GEMINI_API_KEY`, value: your key. Secrets are passed to the container as
   environment variables and are not visible to visitors.
2. **New variable** (not secret) for any setting you want to change from `.env.example`, for
   example:

   | Variable | Suggested value | Why |
   |----------|-----------------|-----|
   | `API_LLM_CALLS_PER_DAY` | `500` | Protects your free-tier quota (all visitors together). |
   | `API_LLM_CALLS_PER_DAY_PER_IP` | `100` | One visitor cannot use the whole budget. |
   | `MAX_PAGES_PER_SCAN` | `3` | Keeps scans short on the free CPU. |

3. The Space restarts after each change. Without the secret, the app still works: scans use
   axe-core and the keyboard agent only.

---

## 4. Check the proxy and per-IP settings (important)

All per-visitor limits (scans per hour, queue, scan time, LLM share) count by client address.
On Hugging Face, the app sees the platform proxy's address, not the visitor's, so with the
default `TRUST_PROXY_HEADERS=false` **all visitors share one set of limits**: one busy visitor
can block everybody. To fix that, find out how many proxies add themselves to
`X-Forwarded-For`, then trust exactly that many.

1. In the Space, add the variable `LOG_LEVEL` = `DEBUG` (temporarily).
2. Open the Space and start one scan of `https://example.com/`.
3. Open **Logs -> Container** and find the line starting with `Client address check:`. It
   shows the socket address, the `X-Forwarded-For` entries, and the key the limits used.
4. Look up your own public IP address (for example by searching "what is my IP"). In the
   `X-Forwarded-For` list, count from the **end**: if your address is the last entry, the hop
   count is 1; second to last, 2; and so on.
5. Set the variables `TRUST_PROXY_HEADERS` = `true` and `TRUSTED_PROXY_HOPS` = that number.
6. Repeat steps 2 and 3. The `limit key` must now be your own address (or, on IPv6, the /56
   network it belongs to). Try it from a second network too (for example your phone on mobile
   data): the two must get different keys.
7. Set `LOG_LEVEL` back to `INFO` (the debug lines contain visitor addresses).

**Why not just trust the header?** Everything before the trusted entries is written by the
visitor and can be faked. With too large a hop count, a visitor can choose their own key and
escape every limit; with too small a count, everyone shares the proxy's key. If you are unsure,
leave `TRUST_PROXY_HEADERS=false`: that is safe, only stricter.

---

## 5. Check the deployment

- `https://<hf-user>-accessagent.hf.space/healthz` returns `{"status":"ok"}`.
- Scan a small site you know. The report opens and shows the vision findings (if the key is set).
- Try `http://127.0.0.1/` and `http://169.254.169.254/`: both must be refused with a short
  message that does not show any address.
- Start more scans than `API_SCANS_PER_HOUR_PER_IP` allows: the extra one is refused with HTTP 429.
- Update the live link in `README.md` and the GitHub **About** box.

---

## 6. Things to know about the free Space

- **Data is not kept** across restarts and rebuilds: scan history, reports and the LLM cache
  live in the container. That is fine for a demo; old scans also expire after
  `API_KEEP_SCANS_DAYS`. (Persistent storage is a paid Hugging Face option; AccessAgent does not
  need it.)
- **The Space sleeps** after a period without visitors and takes a minute to wake up.
- **No outbound firewall.** Hugging Face Spaces do not let you set network egress rules, so the
  SSRF guard in AccessAgent is the only protection against scanning internal addresses, and DNS
  rebinding stays a residual risk (see `SECURITY.md`). On a server you control, add egress rules
  that block private address ranges as a second layer.
- **One scan at a time** by default (`API_MAX_CONCURRENT_SCANS=1`), because the free CPU is small.

## 7. Later updates

```powershell
git push origin main   # GitHub (CI runs)
git push space main    # Hugging Face (rebuilds the Space)
```
