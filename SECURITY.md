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
- **Prompt injection** that does more than hide vision-AI findings, for example changing
  axe-core or keyboard results, writing markup into fixes, or reaching other hosts.
- **Escaping the scanner browser's limits**: downloads, popups, unbounded requests or memory.
- **Abuse of the public web app**: getting around the rate limits or the daily LLM budget.
- **Secret leaks**: API keys in logs, reports, responses or the repository.

Out of scope:

- Accessibility findings that are wrong (please open a normal issue).
- A scanned website fooling the **vision AI** into missing a problem. This is a known residual
  risk (see below); reports that make it worse in a new way are still welcome.
- Denial of service that needs more traffic than the documented rate limits allow.
- Vulnerabilities in Chromium/Edge, Python or third-party packages themselves (report them
  upstream), unless AccessAgent uses them in an unsafe way.
- Findings that need a modified configuration such as `ALLOW_LOCALHOST=true`, which is meant for
  local testing only.

## Security design

**Everything from a scanned site is untrusted**, and so is everything the LLM returns.

| Area | Protection |
|------|------------|
| SSRF | Only `http`/`https`, no credentials in URLs; every resolved IP must be globally routable (no loopback, private, link-local, CGNAT, reserved, multicast; IPv4 hidden in IPv6 is unwrapped; IPv4 number tricks are decoded like a browser). Checked for the start URL, every crawled URL, robots.txt and sitemap fetches (each redirect hop), and **every browser request**: HTTP via a Playwright route that checks redirects before they are followed, and WebSockets via a WebSocket route. Service workers and WebRTC are disabled so they cannot bypass the check. |
| Browser sandbox | No downloads, popups closed, permissions denied, audio/video not loaded; caps on requests, response size and total download per scan; JavaScript heap limit; per-page and per-scan timeouts. Fixes are applied only inside AccessAgent's own browser session, never to the live site. |
| Prompt injection | Page content goes to the LLM only as escaped JSON inside marked data blocks; prompts say such text is data. Model output must match strict schemas; the fix agent may only propose plain-text values for allow-listed attributes, and AccessAgent builds and escapes the DOM patch. Pages that address the AI are flagged in the report. axe-core and the keyboard agent do not use the LLM. |
| XSS | Jinja2 autoescape in the report, `textContent` only in the web UI, only `http(s)` links, strict Content-Security-Policy (the report allows no scripts at all), `nosniff`, JSON exports as attachments. |
| Abuse | Per-IP hourly scan limit, per-IP and global queue limits, server-side caps on pages and time, daily LLM budgets for the whole app and per IP. Proxy headers are trusted only when configured, and then only the entry added by the proxy. |
| Secrets | API keys only in `.env` (git-ignored) and held as `SecretStr`; never logged or put in reports or error messages; a pre-commit hook blocks staged keys. The LLM never sees a key and has no tools. |
| Dependencies | `pip-audit` (dev dependency). Last run on 2026-12-16: no known vulnerabilities in the runtime dependencies. The only finding was the venv's own `setuptools` 65.5.0 (packaging tool, not used at runtime), upgraded to 84.2.1. pip-audit does not cover the bundled axe-core JavaScript or the browser; keep Playwright and the browser up to date. |

Every protection above has tests in `tests/` (for example `test_url_safety.py`,
`test_ssrf_browser.py`, `test_browser_sandbox.py`, `test_prompt_injection.py`, `test_xss.py`,
`test_api_abuse.py`).

## Known residual risks

- **DNS rebinding**: the address check and the browser's own DNS lookup happen at different
  moments, so a malicious DNS server could answer differently the second time. Mitigation for
  deployments: block private address ranges with network egress rules (container or firewall).
- **Prompt injection against the vision AI**: a hostile page can still make the vision model
  miss problems on that page. It cannot hide axe-core or keyboard findings, run code or make
  AccessAgent contact other hosts, and the report warns when a page seems to address the AI.
- **Browser vulnerabilities**: a zero-day in Chromium could be exploited by a scanned page. Run
  the app in a container as a non-root user with no secrets in the browser's environment, and
  keep the browser updated.
- **Public history**: in this version anyone can see which URLs were scanned on a shared server.
- **IP-based limits** can be shared (NAT) or bypassed with many addresses; the global limits and
  the daily LLM budget cap the total cost.
