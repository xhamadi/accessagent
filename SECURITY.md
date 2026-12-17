# Security policy

AccessAgent loads websites chosen by its users in a real browser and sends parts of them to an
LLM. That makes hostile websites and abusive users part of its threat model. This page explains
how to report a problem, what is in scope, and how the app protects itself. The full analysis is
in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Supported versions

AccessAgent is a student project without releases yet. Only the latest commit on the `main`
branch is supported; fixes are not backported.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability** (GitHub private vulnerability reporting). Please include:

- what an attacker can do, and what they need (for example "a website being scanned can ...");
- steps to reproduce, ideally a minimal HTML page or request;
- the commit you tested.

You can expect a first answer within 7 days. Once a fix is merged, the report can be made public,
with credit if you want it.

## Scope

In scope:

- **SSRF**: making the scanner (crawler, robots.txt/sitemap fetches or the browser) reach
  internal addresses, other URL schemes or local files.
- **Code execution or XSS**: scanned content or LLM output running as code in the web UI or the
  HTML report.
- **Falsified results**: a scanned page changing axe-core, keyboard or verifier results (our
  scripts run in an isolated JavaScript world for this reason), or prompt injection that does
  more than hide vision-AI findings, such as writing markup into fixes or reaching other hosts.
- **Escaping the scanner's limits**: downloads, popups, unbounded requests, memory, disk or
  time (including on the server process, e.g. through sitemaps).
- **Abuse of the public web app**: getting around the rate limits, the scan-time budget or the
  daily LLM budget, or using the API to learn about the server's internal network.
- **Secret leaks**: API keys in logs, reports, responses or the repository.

Out of scope:

- Accessibility findings that are wrong (please open a normal issue).
- A scanned website fooling the **vision AI** into missing a problem. This is a known residual
  risk (see below); reports that make it worse in a new way are still welcome.
- Denial of service that needs more traffic than the documented rate limits allow (but one
  client keeping the service busy *within* those limits is in scope).
- Vulnerabilities in Chromium/Edge, Python or third-party packages themselves (report them
  upstream), unless AccessAgent uses them in an unsafe way.
- Findings that need a modified configuration such as `ALLOW_LOCALHOST=true`, which is meant for
  local testing only.

## Security design

**Everything from a scanned site is untrusted**, and so is everything the LLM returns.

| Area | Protection |
|------|------------|
| SSRF | Only `http`/`https`, no credentials in URLs; every resolved IP must be globally routable (no loopback, private, link-local, CGNAT, reserved, multicast; IPv4 hidden in IPv6 is unwrapped; IPv4 number tricks are decoded like a browser). Checked for the start URL, every crawled URL, robots.txt and sitemap fetches (each redirect hop), and **every browser request**: HTTP requests are routed to the guard, which downloads them itself and checks redirects before they are followed, and WebSockets go through a WebSocket route. Service workers are blocked. WebRTC (which is not routed and can open TCP connections through TURN) is removed from every page and frame before page scripts run; WebRTC UDP is also disabled by a launch flag. API errors never say what a refused host name resolved to, or whether it resolved at all. |
| Result integrity | axe-core, the keyboard probe, the fix and verifier scripts and all other AccessAgent page scripts run in an **isolated JavaScript world**: the page shares the DOM with them but cannot see or replace their globals (`window.axe`) or built-ins (`Array.prototype`). Values returned from the page that become file names are validated. |
| Browser sandbox | No downloads, popups closed, `window.open` disabled, permissions denied, audio/video not loaded; caps on requests, response size and total download per scan, enforced while streaming: the transfer stops near the cap, and compressed bodies (gzip, deflate) are decoded by AccessAgent in steps that never produce more than the cap, so a small compressed body cannot expand in memory; other encodings are refused. At most 8 downloads at a time; JavaScript heap limit; every screenshot is limited to 12,000 px per side and 30 megapixels in all. Every AccessAgent page script and key press has a timeout; a page that stops responding is marked hung and skipped for the rest of that stage, and each page's re-test in the verifier is also bounded by the fix/verify deadline. Crawl + audit stop at `SCAN_TIMEOUT_SECONDS`; fix + verify get the same time again. Fixes are applied only inside AccessAgent's own browser session, never to the live site. |
| Server resources | Gzipped sitemaps are decompressed with a cap on the *decompressed* size. Finished scans older than `API_KEEP_SCANS_DAYS` are deleted; expired LLM cache entries are pruned. |
| Prompt injection | Page content goes to the LLM only as escaped JSON inside marked data blocks; prompts say such text is data. Model output must match strict schemas; the fix agent may only propose plain-text values for allow-listed attributes, and AccessAgent builds and escapes the DOM patch. Pages that address the AI are flagged in the report. axe-core and the keyboard agent do not use the LLM. |
| XSS | Jinja2 autoescape in the report, `textContent` only in the web UI, only `http(s)` links, strict Content-Security-Policy (the report allows no scripts at all), `nosniff`, JSON exports as attachments. |
| Abuse | Per-IP hourly scan limit (refused requests count too), per-IP scan-time budget (`API_SCAN_SECONDS_PER_HOUR_PER_IP`), per-IP and global queue limits, server-side caps on pages and time, daily LLM budgets for the whole app and per IP. IPv6 clients are limited per /56 (a typical home allocation). Proxy headers are trusted only when configured, and then only the entry added by the trusted proxies (`TRUSTED_PROXY_HOPS`). |
| Secrets | API keys only in `.env` (git-ignored) and held as `SecretStr`; never logged or put in reports or error messages; a pre-commit hook blocks staged keys. The LLM never sees a key and has no tools. |
| Dependencies | `pip-audit` (dev dependency). Last run on 2026-12-16: no known vulnerabilities in the runtime dependencies. The only finding was the venv's own `setuptools` 65.5.0 (packaging tool, not used at runtime), upgraded to 84.2.1. pip-audit does not cover the bundled axe-core JavaScript or the browser; keep Playwright and the browser up to date. |

The protections above have tests in `tests/` (for example `test_url_safety.py`,
`test_ssrf_browser.py`, `test_browser_sandbox.py`, `test_guard_streaming.py`,
`test_isolated_world.py`, `test_hanging_page.py`, `test_prompt_injection.py`, `test_xss.py`,
`test_api_abuse.py`, `test_retention.py`). An independent review
([docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md)) found cases the first tests missed; each
fix has a regression test that fails without it. Tests cannot prove the absence of other gaps.

## Known residual risks

- **DNS rebinding**: the address check and the browser's own DNS lookup happen at different
  moments, so a malicious DNS server could answer differently the second time. Mitigation for
  deployments: block private address ranges with network egress rules (container or firewall).
- **Prompt injection against the vision AI**: a hostile page can still make the vision model
  miss problems on that page. It cannot run code or make AccessAgent contact other hosts, and
  the report warns when a page seems to address the AI.
- **Cloaking**: our scripts are isolated from page scripts, but they read the page's DOM, which
  the site controls. A site can show the scanner different markup than it shows people (for
  example by user agent), as with any automated auditor.
- **WebRTC removal is done by an init script**: it covers every frame and new `iframe` windows,
  but it is a page-level defence. Network egress rules (below) are the backstop for any request
  that does not go through the guard.
- **Proxy setup**: per-IP limits are only as good as the client address the app sees. On a
  platform with its own proxy (Hugging Face Spaces), check the real `X-Forwarded-For` header
  and set `TRUST_PROXY_HEADERS` / `TRUSTED_PROXY_HOPS`; otherwise all users share one limit.
  How to check it: `docs/DEPLOY.md`, step 4.
- **Browser vulnerabilities**: a zero-day in Chromium could be exploited by a scanned page. Run
  the app in a container as a non-root user with no secrets in the browser's environment, and
  keep the browser updated.
- **Public history**: in this version anyone can see which URLs were scanned on a shared server.
- **IP-based limits** can be shared (NAT) or bypassed with many addresses (for example an IPv6
  user with a /48 has 256 /56 networks); the global limits and the daily LLM budget cap the
  total cost.
- **One worker**: the per-IP scan-time budget (30 minutes per hour by default) still lets one
  client use about half of the single scan worker, and two clients all of it. The queue limits
  keep others from being locked out for long, but a busy public demo may need a lower budget.
