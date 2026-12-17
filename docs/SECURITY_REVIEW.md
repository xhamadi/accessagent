# Independent security review (Phase 6)

- **Date:** 2026-12-16
- **Commit reviewed:** `c2e1ff7` (main, clean tree)
- **Reviewer:** a separate Claude Code session with no shared context with the author of Phase 6.
  It started from the code and docs only.
- **Scope:** everything under `src/accessagent/`, `SECURITY.md`, `docs/THREAT_MODEL.md`.
- **Method:** code reading, plus small local experiments for every finding marked *verified*.
  All experiments ran against servers on `127.0.0.1`, using the project's own
  `launch_browser` / `new_context` / `RequestGuard` with `BROWSER_CHANNEL` from settings
  (installed Edge). To test the SSRF guard on one machine, a test checker treated the fixture
  site's port as "public" and every other loopback port as internal (the real
  `UrlSafetyChecker` with `allow_localhost=False`). No external website was contacted and `.env`
  was not read. No code was changed.

## Summary

| # | Severity | Finding | Status |
|---|----------|---------|--------|
| 1 | **High** | Gzip bomb in a sitemap exhausts the **server's** memory | verified |
| 2 | **High** | WebRTC TURN over TCP gets past the SSRF guard (TCP connections to internal hosts) | verified |
| 3 | **Medium** | A scanned page can fake axe-core, keyboard and verifier results | verified (axe), by reading (keyboard, verifier) |
| 4 | **Medium** | Response size cap is applied only after the whole response has been downloaded into memory | verified |
| 5 | **Medium** | Page-controlled vision candidate IDs become file names (path traversal on Windows) | verified |
| 6 | **Medium** | One client can keep the only scan worker busy almost all the time (hanging page + hard timeout) | verified (hang), by reading (scheduling) |
| 7 | Low | Error messages make the public API a DNS oracle for internal names | verified |
| 8 | Low | Per-IP limits: IPv6 clients and the proxy setup on Hugging Face | by reading |
| 9 | Low | No retention for scan folders, unbounded full-page screenshots, LLM cache | by reading |
| 10 | Info | Claims in `SECURITY.md` / `THREAT_MODEL.md` that the code does not back up | - |

Severity is judged for the intended deployment: a public web app, one scan worker, Docker on
Hugging Face Spaces (Linux), free-tier LLM quota.

---

## 1. Gzip bomb in a sitemap exhausts the server's memory - High

**File:** `src/accessagent/crawler/sitemap.py`, `parse_sitemap` (lines 31-37)

`safe_get` caps the *compressed* body at `SITEMAP_MAX_BYTES` (5 MB). `parse_sitemap` then calls
`gzip.decompress(content)`, which inflates the whole stream into memory, and only afterwards
compares the length with the cap. Deflate reaches about 1000:1 on repeated bytes, so a 5 MB file
becomes about 5 GB, and `gzip.decompress` needs extra working memory on top of that.

This runs in the **web server process** (the scan's worker thread), not in the browser, so the
browser sandbox limits and `BROWSER_JS_HEAP_MB` do not help. An out-of-memory kill takes down
the whole app for every user. The sitemap is fetched for every scan (`/sitemap.xml` by default,
or whatever `Sitemap:` lines in robots.txt point to on the same site), and up to
`MAX_SITEMAP_FILES = 5` of them are fetched in sequence.

**Reproduce (verified):**

```python
import gzip, io, tracemalloc
from accessagent.crawler.sitemap import parse_sitemap

buf = io.BytesIO()
with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9) as f:
    for _ in range(300):
        f.write(b"\0" * (1 << 20))
tracemalloc.start()
parse_sitemap(buf.getvalue())
print(tracemalloc.get_traced_memory()[1] >> 20, "MB")
```

A 306 KB input gave a **601 MB** peak and returned `([], [])`. At the 5 MB cap, that would be
about 10 GB. An attacker only needs to host `sitemap.xml` (gzip bytes, any extension) on their
own site and submit one scan.

**Suggested fix:** decompress in a stream and stop at the cap, e.g.
`zlib.decompressobj(16 + zlib.MAX_WBITS)` and `decompress(data, max_length=SITEMAP_MAX_BYTES + 1)`,
or read from `gzip.GzipFile(fileobj=BytesIO(content)).read(SITEMAP_MAX_BYTES + 1)`. Treat
"more than the cap" as an invalid sitemap. Add a regression test with a small bomb (a few MB
uncompressed against a lowered cap) that checks peak memory or that `read` is bounded.

---

## 2. WebRTC TURN over TCP gets past the SSRF guard - High

**Files:** `src/accessagent/browser.py` (`browser_args`), `docs/THREAT_MODEL.md` row 1.8,
`SECURITY.md` (SSRF row)

The guard relies on Playwright routing (`context.route`, `context.route_web_socket`). WebRTC
traffic is not routed. The threat model says the launch flag
`--force-webrtc-ip-handling-policy=disable_non_proxied_udp` means "no WebRTC UDP traffic at all",
and that is true for UDP. But that policy only turns off **UDP**: Chromium still makes **TCP**
connections to TURN servers (`turn:host:port?transport=tcp`). These connections go straight from
the browser's network stack to any host and port the page chooses, and nothing checks the address.

**Reproduce (verified):** a TCP listener on `127.0.0.1:<P>` stood in for an internal service.
The scanned page contained:

```html
<script>
const pc = new RTCPeerConnection({iceServers: [{
  urls: 'turn:127.0.0.1:<P>?transport=tcp', username: 'u', credential: 'p'}]});
pc.createDataChannel('x');
pc.createOffer().then(o => pc.setLocalDescription(o));
</script>
```

With the guard installed and the internal port blocked by the checker, the listener received a
TCP connection (and the TURN Allocate request bytes). `guard.blocked` did not list it. The
existing test only checks for missing *UDP* ICE candidates, so it passes anyway.

**Impact:** a scanned page can make the server open TCP connections to internal addresses,
including cloud metadata or a service on the same Docker network. Through the
`icecandidateerror` event and timing, it can also map open ports. The bytes sent are TURN
framing, so this is mostly a port scanner and blind-request primitive, not a full HTTP SSRF.
It is still a direct bypass of a control the docs list as "handled".

**Suggested fix (in order of strength):**

1. Turn WebRTC off in the page before any page script runs: `context.add_init_script` that
   deletes or replaces `RTCPeerConnection`, `webkitRTCPeerConnection`, `RTCDataChannel` (in
   every frame; init scripts run in iframes too). Workers cannot create peer connections.
2. Also route the browser through a proxy that only allows ports 80/443 to public addresses.
   With a proxy configured, `disable_non_proxied_udp` also sends TURN/TCP through the proxy.
3. Rely on network egress rules in the container (already the documented answer for DNS
   rebinding). Without them this is not covered.

Add a regression test that runs the page above against a local TCP listener and asserts that no
connection arrives.

---

## 3. A scanned page can fake axe-core, keyboard and verifier results - Medium

**Files:** `src/accessagent/agents/rule_auditor.py` (`run_axe`),
`src/accessagent/agents/js/keyboard_probe.js` (line 2), `src/accessagent/agents/verifier.py`,
and every `page.evaluate` of our scripts

All of AccessAgent's in-page code runs in the page's **main JavaScript world**, which the scanned
page controls. Two examples:

- `run_axe` injects axe-core **only if `window.axe` is undefined**:
  `if not await page.evaluate("typeof window.axe !== 'undefined'")`. A page that defines its own
  `window.axe = {run: async () => ({violations: [], incomplete: []})}` is never audited by the
  real axe-core. The report still prints the bundled axe version.
- `keyboard_probe.js` starts with `if (window.__accessagentKb) return true;`. A page that defines
  `window.__accessagentKb` first supplies every answer the keyboard agent uses.

Even when our script is injected, the page can change `Array.prototype`, `Element.prototype`,
`getComputedStyle` and similar globals that our scripts call. (Finding 5 uses this.) The verifier
re-tests fixes with the same in-page code, so a page can also make every fix "verified".

**Reproduce (verified for axe):** the same markup (an image without `alt`, an empty link) gave
**3** axe issues normally and **0** issues when the page's `<head>` contained
`<script>window.axe = {run: async () => ({violations: [], incomplete: []})};</script>`.

**Impact:** a website can make AccessAgent report it as clean (score, axe and keyboard findings,
"verified" fixes). Nothing escapes the sandbox; this hits the "report correctness" asset. It
contradicts `SECURITY.md` ("It cannot hide axe-core or keyboard findings") and threat-model row
1.10 ("injection cannot hide their findings"). Those sentences are about *prompt* injection,
but readers will take them as a general guarantee.

**Suggested fix:**

- Run our scripts in an **isolated world**: open a CDP session
  (`context.new_cdp_session(page)`), call `Page.createIsolatedWorld` for the main frame, and run
  axe and the probes with `Runtime.evaluate` / `Runtime.callFunctionOn` in that context. Pages
  cannot reach isolated-world globals or prototypes, only the shared DOM. All supported browsers
  (Chromium, Edge) have CDP.
- At the very least, always inject our own axe-core under a private name, keep a reference to
  `run` taken right after injection, and check `result.testEngine.version` against
  `axe_version()`. Do not reuse a `window.__accessagentKb` the page might have created.
- Reword `SECURITY.md` / the threat model until this is done: a hostile page can falsify
  results, it just cannot do so *through the LLM*.

---

## 4. Response size cap is applied after the response is fully buffered - Medium

**File:** `src/accessagent/browser.py`, `RequestGuard._handle` (lines 197-225)

`route.fetch()` downloads the **whole** body into the Playwright driver's memory. After that,
`len(await response.body())` copies it into Python, and only then is it compared with
`max_response_bytes`. The per-scan byte limit (`stats.bytes > max_total_bytes`) is checked
*before* each request, so it never stops a request that is already running. A page can start
many large requests in parallel (`fetch()` in a loop); each one is fully buffered until
`page_timeout_seconds`.

**Reproduce (verified):** with `GuardLimits(max_response_bytes=1 MiB)`, a page with
`<img src="/big.bin">` (40 MiB response) made the fixture server send **all 41,943,040 bytes**
before the guard recorded `too_large` and aborted the request.

**Impact:** memory and bandwidth exhaustion of the server (Node driver plus Python copies). The
docs present `MAX_RESPONSE_MB` / `MAX_SCAN_MB` as caps on memory and download size.

**Suggested fix:** reject based on `Content-Length` before reading the body. For responses
without a length, or that lie about it, Playwright's `route.fetch` cannot stream. The options
are fetching through our own `httpx` client with a streamed, capped read (and the same IP check
on the connected socket), or putting a size-limiting proxy in front of the browser. Also cap
requests *in flight* per scan (a semaphore in `_handle`) so `max_requests` cannot all be
buffered at the same time. Update the docs to say what the cap really limits today.

---

## 5. Page-controlled vision candidate IDs become file names - Medium

**Files:** `src/accessagent/agents/js/vision_candidates.js` (line 20),
`src/accessagent/agents/vision_auditor.py` (`select_candidates` line 239, `_save_evidence`
line 525)

Candidate IDs (`e1`, `e2`, ...) are created in page JavaScript and returned through `out.push`.
The page can override `Array.prototype.push` (see finding 3) and rewrite `id`. Python trusts the
value (`id=str(item["id"])`) and later builds a path from it:
`self.evidence_dir / f"{page_index:03d}-{element_id}.jpg"`.

**Reproduce (verified):** a page with

```js
const realPush = Array.prototype.push;
Array.prototype.push = function (...items) {
  for (const it of items) if (it && typeof it === 'object' && 'kind' in it && 'box' in it)
    it.id = '../../../../pwned';
  return realPush.apply(this, items);
};
```

made `vision_candidates.js` return `['../../../../pwned', '../../../../pwned']`. On Windows,
`Path(".../vision/001-../../../../pwned.jpg").write_bytes(...)` wrote the file **outside the scan
folder**, because Windows resolves `..` as text (`001-..` does not need to exist). On Linux, the
`001-..` folder must exist, so the write fails with `FileNotFoundError` instead. That error is
not caught in the vision loop, so the vision results for that page are lost. Duplicate IDs also
let the page make one verdict overwrite another (`by_id`).

**Impact:** on a Windows host (the documented local dev setup, and anyone running the web app
on Windows), a scanned page can write JPEG files (content: a crop of its own rendering) to any
folder the process can write to, with names it chooses (`*.jpg`). On Linux, it can only stop
the vision auditor on that page.

**Suggested fix:** never use page-supplied values in paths or as keys. Make IDs in Python (the
list index), or validate with `re.fullmatch(r"e\d{1,5}", id)` and drop duplicates. For
`_save_evidence`, also check `path.resolve().is_relative_to(evidence_dir.resolve())`, as
`report/html.py` already does when reading. Do the same check wherever evidence or screenshot
files are written (`page_audit.py` uses `issue.id` and `slug()`, which are safe today).

---

## 6. One client can keep the only scan worker busy - Medium

**Files:** `src/accessagent/api/manager.py` (`_hard_timeout`, limits),
`src/accessagent/agents/fix_agent.py` line 292, `src/accessagent/agents/verifier.py` lines
117-127, `src/accessagent/agents/keyboard_agent.py`

`page.evaluate` has **no timeout** in Playwright; `set_default_timeout` does not apply to it. A
page that starts a busy loop after `load` (`setTimeout(() => { while (true) {} }, 200)`) blocks
every later `evaluate`. The crawl and audit steps wrap theirs in `asyncio.wait_for`, but they
still each wait their full step timeout (axe 60 s, screenshot 60 s, injection check 60 s,
keyboard 120 s...). The fix and verify stages call `page.evaluate` without any timeout and do not
look at the scan deadline, so they hang until the hard timeout:
`scan_timeout_seconds * 2 + 60` = **660 s** with defaults.

**Reproduce (verified):** on such a page, `page.evaluate("() => document.title")` was still
pending after 8 s with `set_default_timeout(3000)`.

**Impact:** defaults are 1 concurrent scan, 10 scans per hour per IP and 2 queued per IP. One IP
can submit 10 such scans per hour, each holding the only worker for about 11 minutes: about
110 minutes of worker time per hour. A single client can make the service unusable for
everyone, within the documented rate limits (so it is not covered by the "more traffic than the
rate limits allow" exclusion in `SECURITY.md`).

**Suggested fix:** wrap every `page.evaluate` of our scripts in `asyncio.wait_for` (one helper),
and make fix/verify respect a stage deadline. Make the hard timeout close to the documented
`SCAN_TIMEOUT_SECONDS`. Add a per-IP budget of *worker seconds* per hour (or count a timed-out
scan as several scans). Optionally detect a hung renderer (one `evaluate("1")` with a short
timeout) and skip the remaining steps for that page.

---

## 7. Error messages make the public API a DNS oracle - Low

**Files:** `src/accessagent/crawler/url_safety.py` (messages), `src/accessagent/api/manager.py`
(`start`, `_public_error`), `src/accessagent/crawler/crawler.py` (`_skip` detail)

A refused start URL returns `400 "This address cannot be scanned: host 'db.corp.internal'
resolves to non-public address 10.20.30.40"` (verified with a stub resolver). Resolver errors
are passed through too (`[Errno 11001] getaddrinfo failed`). The check runs *before*
`limiter.check`, so these lookups are free and unlimited. Anyone can use the server's resolver
to learn the internal addresses of names only it can resolve (cluster DNS, `*.internal`,
split-horizon zones). The same text goes into `skipped[].detail` in public scan results.

**Suggested fix:** show a fixed message to API users ("This address points to a private or
unreachable network") and keep the details in server logs. Count refused requests in the rate
limiter as well.

---

## 8. Per-IP limits: IPv6 and the proxy setup - Low

**Files:** `src/accessagent/api/app.py` (`client_key`), `src/accessagent/api/manager.py`

- The client key is the full address. An IPv6 user usually controls a whole /64 (2^64
  addresses), so the hourly limit, the per-IP queue limit and the per-IP LLM budget do not apply
  to them in practice. Only the global limits stay. **Fix:** key IPv6 clients by their /64
  (`ipaddress.ip_network(f"{ip}/64", strict=False)`).
- Hugging Face Spaces runs the app behind its own proxy. With the default
  `TRUST_PROXY_HEADERS=false`, every user then has the proxy's address, so "per IP" really means
  "everyone" (one user can use up the hourly limit and the per-IP LLM share for all). With
  `true`, the code uses the *last* `X-Forwarded-For` entry, which is only right with exactly one
  trusted proxy. If the platform adds more hops, the key is again an internal proxy address.
  **Fix:** document the setting for the Phase 7 deployment, check what address the app actually
  sees there, and consider a configurable number of trusted hops.

---

## 9. Disk growth: no retention, unbounded screenshots - Low

**Files:** `src/accessagent/api/manager.py`, `src/accessagent/agents/page_audit.py` line 64,
`src/accessagent/llm/cache.py`

Nothing ever deletes `data/scans/<id>/` (result, report, full-page PNGs, evidence crops) or the
SQLite rows. Full-page screenshots are not limited in height, so a very tall page gives a very
large PNG per page. Expired LLM cache entries are skipped but not deleted. On a small container
disk, the documented rate limits are enough to fill it over time.

**Suggested fix:** a retention job (e.g. delete scan folders older than N days, or keep the
latest N scans), a cap on screenshot height (`clip` to e.g. 10,000 px or capture the viewport
plus crops), and pruning of the LLM cache when writing.

---

## 10. Claims that the code does not back up - Info

| Where | Claim | Reality |
|-------|-------|---------|
| THREAT_MODEL 1.8, SECURITY.md SSRF row | WebRTC is disabled so it cannot bypass the check ("handled") | Only UDP is disabled; TURN over TCP still connects (finding 2). |
| THREAT_MODEL 1.10, SECURITY.md residual risks | Injection "cannot hide axe-core or keyboard findings" | A page can replace axe-core and the keyboard probe (finding 3). |
| SECURITY.md browser sandbox, THREAT_MODEL 1.12 | Caps on response size and total download per scan | The response is fully downloaded before the size check (finding 4). |
| THREAT_MODEL 1.12 | Per-page and per-scan timeouts | `page.evaluate` in fix/verify has no timeout; a scan can run 2x `SCAN_TIMEOUT_SECONDS` + 60 s (finding 6). |
| THREAT_MODEL 2.7 | "evidence files are embedded only from inside the scan directory" | True for reading; *writing* evidence can leave the folder on Windows (finding 5). |
| sitemap.py docstring | "input size is capped by the caller" | Only the compressed size is capped (finding 1). |
| SECURITY.md | "Every protection above has tests" | The tests exist but miss these cases (TURN/TCP, page-defined `window.axe`, streamed size cap, gzip ratio). |

---

## What was checked and found sound

**SSRF / URL policy** (`crawler/url_safety.py`, `crawler/fetch.py`, `browser.py`)

- Scheme allow-list (`http`/`https`), credentials refused, whitespace refused, invalid ports
  refused.
- Every resolved address must be public; a name with one private address is refused. IPv6 zone
  IDs are stripped before parsing.
- IPv4 number forms (decimal, hex, octal, short forms) are decoded like a browser does, without
  DNS. IPv4 embedded in IPv6 (mapped, NAT64, 6to4, Teredo, IPv4-compatible) is unwrapped;
  site-local, reserved and unspecified IPv6 are refused.
- `localhost` / `*.localhost` names are refused unless `allow_localhost`; with it, only
  loopback addresses pass (other private ranges are still refused).
- `safe_get` (robots.txt, sitemaps) checks every redirect hop, caps hops and caps body size
  while streaming. The httpx client uses `trust_env=False` (no proxy settings from the
  environment).
- `RequestGuard`: every routed request is checked; redirects are fetched with
  `max_redirects=0` and the `Location` target is checked before the browser follows it. Only
  `data:`, `blob:`, `about:` skip the check; other schemes are blocked. WebSockets go through
  `route_web_socket`. Service workers are blocked.
- Verified in the experiment: `<link rel=prefetch>` to an internal port was blocked by the guard,
  and `<link rel=preconnect>` did not reach the internal listener.
- Popups, including `window.open(..., 'noopener')`, were all closed (5 of 5 in the experiment).
- The `new_context` "probe" page that reads the user agent runs in a separate context without
  the guard, but it only evaluates `navigator.userAgent` on `about:blank`.
- The crawler only follows same-site links, re-checks each URL before loading it, and checks the
  final URL after redirects.

**XSS / HTML injection**

- Report: Jinja2 autoescape is on (also for strings), no `|safe` on scanned data, links go
  through `http_url`, evidence images are embedded only from inside the scan folder with an
  extension allow-list and a size cap. The report is served with a CSP that allows no scripts.
- Web UI: all scan data goes through `textContent` / `setAttribute` (`el()` helper), links are
  built only from server scan IDs, and the hash route only accepts the scan-ID pattern. The UI
  CSP has no inline scripts.
- `nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options`, JSON exports served as
  attachments.
- LLM fix output: only allow-listed attribute names, control characters removed, length
  capped; `<label>` / `<title>` markup is built and escaped by AccessAgent. Patches are applied
  only inside our own browser.

**Prompt injection**

- Page content goes into prompts as JSON inside marked blocks, with `<`, `>`, `&` escaped, so a
  page cannot close a block. Model output is validated against strict Pydantic schemas and only
  mapped to known element IDs. The LLM has no tools and never sees a key. (Model-level
  fooling of the vision AI remains the documented residual risk.)

**Public API abuse**

- CSRF: a cross-site "simple" POST cannot start a scan. FastAPI 0.168 returns 422 for both
  `text/plain` and a body with no `Content-Type` (tested).
- Request model limits (URL length, `max_pages` bounds); server-side limits can only be lowered
  by the client; global and per-IP queue limits are checked before the hourly limiter; the
  limiter forgets idle clients.
- Daily LLM budget: calls are reserved before a scan starts, so concurrent scans cannot
  overspend. Unused calls are returned, and a failed or timed-out scan keeps its whole
  reservation. Rate-limited (429) calls are not charged; the fix agent and verifier use the same
  per-scan client and budget. Cache hits do not use quota.
- `X-Forwarded-For` is ignored unless configured, and then only the last entry is used.
- SQLite: all queries are parameterised; `update()` checks column names against an allow-list;
  the usage table stores a salted hash of the IP, not the IP.
- Scan IDs must match `^\d{8}-\d{6}-[0-9a-f]{6}$` before any file access; file names in scan
  folders come from IDs and `slug()` (`[a-z0-9-]` only); `StaticFiles` handles static paths.
- Users see fixed error messages for unexpected failures (`_public_error`); no tracebacks.

**Secrets**

- Keys are `SecretStr`. The Gemini SDK sends the key in a header, not the URL. Provider errors
  are reduced to codes and labels before they reach logs, notes or the API. `/api/config`
  returns limits only. The key never goes to the browser or the crawler's HTTP client.

**Other**

- Sitemap XML: Python 3.11's expat blocks entity-expansion attacks; the compressed body size is
  capped (but see finding 1 for the decompressed size).
- robots.txt: size-capped, unreadable robots.txt is treated as "disallow all", the crawl delay
  from robots.txt is capped.

## Not covered

- DNS rebinding (already documented as accepted, with egress rules as the mitigation).
- Browser and dependency CVEs, `pip-audit` results (not re-run: slow network).
- The Docker image and Hugging Face deployment (Phase 7; not in the repo yet).
- A live LLM run; prompt-injection behaviour of the real model was not tested.

---

## Resolution (2026-12-17)

Every finding was fixed in its own commit, by the author of Phase 6, after this review. Each fix
has a regression test that was run against the code *before* the fix and failed there (for 3,
by switching the new helper back to the page's own world; for 6, by removing the script
timeout). The full suite passed before each commit.

| # | Finding | Fix | Regression test | Commit |
|---|---------|-----|-----------------|--------|
| 1 | Gzip bomb in a sitemap | Streamed decompression with a cap on the decompressed size (`gunzip_capped`) | `test_urls_robots_sitemap.py::test_gzip_bomb_sitemap_is_rejected_without_inflating_it` (peak memory) | `d0aea76` |
| 2 | WebRTC TURN over TCP | Init script removes `RTCPeerConnection` and related constructors in every frame, also on new iframe windows; `window.open` returns `null` (popups through forms are still closed by the guard) | `test_browser_sandbox.py::test_webrtc_turn_over_tcp_opens_no_connection` (local TCP listener, main page, iframe, popup) | `f07ea09` |
| 3 | Page can fake axe, keyboard and verifier results | All AccessAgent page scripts, axe-core included, run in a CDP isolated world (`accessagent/isolated_world.py`); the page's `window.axe`, `window.__accessagentKb` and tampered built-ins are invisible to them | `test_isolated_world.py` with `fake_results.html` | `ba3ba21` |
| 4 | Size cap after full buffering | The guard downloads responses itself with httpx, streamed: refused on `Content-Length`, stopped at the cap while reading, at most 8 in flight, whole-response deadline; Set-Cookie and redirects kept | `test_guard_streaming.py` (server counts bytes sent: 40 MB before, under 8 MB after) | `eaa2eb4` |
| 5 | Page-controlled IDs as file names | IDs must match `e\d{1,6}`, duplicates dropped; evidence path must resolve inside the evidence folder; write errors no longer lose the page's vision results | `test_vision_rules.py::test_page_supplied_candidate_ids_are_validated`, `::test_evidence_is_only_written_inside_the_evidence_folder` | `f91bbc5` |
| 6 | One client keeps the worker busy | Timeout on every page script (`PAGE_TIMEOUT_SECONDS` x 2), page marked hung after one timeout; crawler links/title read the same way; fix and verify stop at their own deadline; per-IP scan-time budget `API_SCAN_SECONDS_PER_HOUR_PER_IP` (default 1800 s) | `test_hanging_page.py`, `test_api_abuse.py::test_worker_time_budget_window`, `::test_api_refuses_a_client_that_used_its_scan_time` | `91bc803` |
| 7 | DNS oracle in error messages | `UnsafeUrlError.public`: fixed reasons without addresses or resolver errors for API users and `skipped[].detail`; details only in the log; refused requests count against the hourly limit | `test_api_abuse.py::test_refused_addresses_do_not_reveal_internal_dns` | `dcc11b5` |
| 8 | Per-IP limits: IPv6 and proxies | IPv6 clients keyed by /64 (IPv4-mapped unwrapped); `TRUSTED_PROXY_HOPS` picks the right `X-Forwarded-For` entry | `test_api_abuse.py::test_ipv6_clients_share_limits_per_64`, `::test_client_key_with_proxy_hops` | `e2a5306` |
| 9 | Disk growth | `API_KEEP_SCANS_DAYS` (default 30) deletes finished scans and folders (at startup and after each scan) and old usage rows; full-page screenshots cut at 12,000 px; expired LLM cache files deleted | `test_retention.py` | `5ee13cb` |
| 10 | Claims not backed by the code | `SECURITY.md` and `docs/THREAT_MODEL.md` corrected: rows 1.8, 1.12 and 2.4 rewritten, rows 1.15-1.18 and 2.8-2.10 added, the "cannot hide axe/keyboard findings" sentence removed, "every protection has tests" replaced | - (documentation) | `2480a48` |

**Not fully fixed (documented instead):**

- **2 (WebRTC):** the removal is a page-level init script. It covers the main page, every frame
  and new iframe windows (tested), but it is not a network-level control. Network egress rules
  in the deployment remain the backstop, as for DNS rebinding.
- **3 (isolation):** our scripts are protected, the DOM is not: a site can still serve the
  scanner different markup than it serves people (cloaking).
- **4 (size cap):** the guard's own HTTP client resolves names separately from the safety check,
  so DNS rebinding is unchanged (already accepted, egress rules).
- **6 (time):** the hard timeout is still 2 x `SCAN_TIMEOUT_SECONDS` + 60 s, but only as a
  backstop; the stages now stop themselves. A hanging page costs one script timeout per stage.
- **8 (proxies):** what address the app sees on Hugging Face Spaces can only be checked on the
  real deployment (Phase 7). Until then the documented default (`TRUST_PROXY_HEADERS=false`)
  means all users behind the platform's proxy share one set of per-IP limits.

---

## Re-check (2026-12-17)

The same reviewer checked the fixes against `main` at `6010053` (the twelve commits from
`d0aea76` to `6010053`). Method as before: read every changed file, repeat the original
experiments with the new code, and try to get around each fix. Everything ran against
`127.0.0.1` with the installed Edge (`BROWSER_CHANNEL` from settings), using the real
`new_context`, `RequestGuard`, isolated world and agents. No code was changed. The full
test suite passes on this commit (`313 passed, 2 deselected` (the `live` tests), 5 min 33 s).

### Verdict per finding

| # | Finding | Verdict | Evidence |
|---|---------|---------|----------|
| 1 | Gzip bomb in a sitemap | **Fixed** | `gunzip_capped` inflates with `max_length = cap + 1` and refuses on overflow or leftover input; the old 306 KB → 601 MB case can no longer allocate more than the cap. |
| 2 | WebRTC TURN over TCP | **Fixed** (page-level, as documented) | No connection reached the internal listener from any of 10 vectors: main page, `frames[0]`, `window[1]`, nested `frames[2].frames[0]`, `contentDocument.defaultView`, `srcdoc` iframe, `data:` iframe, `blob:` iframe, a dedicated Worker (no WebRTC there), a popup opened by `form.submit()` with `target=_blank` (closed by the guard). Each frame reported `RTCPeerConnection is not a constructor`. Egress rules are still the backstop, as the docs say. |
| 3 | Page can fake axe / keyboard / verifier | **Fixed** | The page with its own `window.axe` *and* a broken `Array.prototype.push` now gives **3** issues (`html-has-lang`, `image-alt`, `link-name`), the same as the honest page (was 0). Keyboard probe, fix context, patch, vision and crawler link scripts all go through `page_eval` (isolated world); the only main-world `evaluate` calls left are on our own blank helper pages (`ImageShrinker`, the user-agent probe). Cloaking remains, as documented. |
| 4 | Size cap after full buffering | **Partly fixed** | Plain responses: with a 1 MiB cap and no `Content-Length`, the server sent 6 MiB (was 40 MiB) before the guard stopped, so the transfer does stop. **But** compressed responses are not bounded in memory: see new finding N1. |
| 5 | Page-controlled IDs as file names | **Fixed** | In the isolated world the `Array.prototype.push` hook no longer changes IDs (`['e1', 'e2']`). `select_candidates` on forged input keeps only `e1` (drops `../../../../pwned` and the duplicate). `_save_evidence` re-validates the ID, checks the resolved path is inside the evidence folder and catches `OSError`. |
| 6 | One client keeps the worker busy | **Partly fixed** | A page that hangs after `load` now raises `PageHungError` after the script timeout (5 s in the test) and the next call on that page fails at once (0.00 s). Fix and verify check their deadline between pages. **But** the verifier's keyboard re-check has no timeout and can still run until the hard timeout: see N2. The per-IP scan-time budget (1800 s/hour) still lets one key use about half of the single worker, and two keys all of it (see 8). |
| 7 | DNS oracle in error messages | **Fixed** (small residual) | API errors and `skipped[].detail` now show `exc.public`, which never contains an address or resolver error (checked: `db.corp.internal` → "the host points to a private, local or reserved network address"). Refused requests now count against the hourly limit. Residual: the two public messages still tell apart "name does not resolve" and "name resolves to a private address", so whether an internal name *exists* is still visible, at 10 questions per hour per key. Acceptable; a single message for both would close it. |
| 8 | Per-IP limits: IPv6 and proxies | **Partly fixed** | `limit_key` groups IPv6 by /64 and unwraps IPv4-mapped addresses (checked). But ISPs usually give customers a /56 or /48, i.e. 256 to 65,536 different /64 keys, so an IPv6 user can still multiply every per-key limit (hourly scans, queue, scan time, LLM share). Grouping by /56 or /48 would cost little. The Hugging Face proxy question is open, as the author documents. |
| 9 | Disk growth | **Partly fixed** | Retention deletes old scan folders and rows only after checking the ID pattern and that the folder is directly under `DATA_DIR` (good). Expired LLM cache files are deleted. `full_page_screenshot` caps both sides at 12,000 px. **But** the cap is per side (up to 144 Mpx per page) and `crop_regions` checks only the height: see N3. |
| 10 | Claims not backed by the code | **Partly fixed** | Rows 1.8, 1.10, 1.12, 2.4 and the "cannot hide axe/keyboard findings" sentence are corrected and match the code, except three new statements: "the transfer stops at the cap" (true on the wire, not in memory: N1), "Every page script has a timeout, and a page that stops responding is skipped for the rest of that stage" (not for keyboard presses in the verifier: N2), and "full-page screenshots cut at 12,000 px" (not in `crop_regions`: N3). |

### New problems found in the fixes

**N1 - Medium - Compressed responses expand in the server's memory before the size check**
(`src/accessagent/browser.py`, `RequestGuard._fetch`)

The guard sends `accept-encoding: gzip, deflate`, and httpx decodes the body inside
`aiter_bytes()`. The size check runs on each *decoded* chunk, but one network read (up to
64 KiB) can inflate to about 64 MiB before the check sees it, and up to 8 downloads run at once.
This runs in the web server process, which is the same class of problem as finding 1.

*Reproduce (verified):* a page runs `for (let i = 0; i < 8; i++) fetch('/gz.bin?' + i)`; the
server answers each with `Content-Encoding: gzip` and 400 KB of gzipped zeros (400 MiB
decoded). With `max_response_bytes = 1 MiB`, all 8 were refused as `too_large`, but Python's
traced peak memory reached **594 MiB** (one request alone: 142 MiB).

*Suggested fix:* read `response.aiter_raw()` and decode yourself with
`zlib.decompressobj(...).decompress(chunk, max_length=remaining + 1)`, carrying
`unconsumed_tail` into the next call, so no single step can produce more than the cap. Or
request `accept-encoding: identity` and refuse a response that is still encoded (also covers
`br`/`zstd` if those decoders are ever installed). Add a test like the one above that checks
peak memory, as `test_urls_robots_sitemap.py` does for sitemaps.

**N2 - Medium/Low - The verifier's keyboard re-check can still hang until the hard timeout**
(`src/accessagent/agents/verifier.py` `_recheck_keyboard`,
`src/accessagent/agents/keyboard_agent.py` `_press`, `_confirm_trap`)

`page.keyboard.press()` has no timeout and does not return while the page's main thread is
blocked. The crawl stage wraps the keyboard agent in `asyncio.wait_for(step_timeout * 2)`, but
the verifier calls `self.keyboard.audit()` without any timeout, and `_press` presses the key
*before* its timed `page_eval`. A page can hang only when focus reaches one element, or only
when it sees AccessAgent's patch in the DOM, so the crawl-stage walk passes and the verify-stage
walk hangs. The scan then runs until `2 x SCAN_TIMEOUT_SECONDS + 60` s (660 s by default),
fails with "took too long" and loses its whole result. (`_press` also catches `PageHungError`
as "navigated", which hides the hang from the caller.)

*Reproduce (verified):* page with two links and
`document.addEventListener('focusin', (e) => { if (e.target.textContent === 'two') { while (true) {} } })`.
`KeyboardAgent(250).audit(page, ...)` with a 5 s script timeout was still running after 30 s
(stopped by my outer `wait_for`). `page.keyboard.press("Tab")` and `page.screenshot()` on a
hung page also did not return within 8 s.

*Suggested fix:* wrap `keyboard.press` in `asyncio.wait_for` (one helper, same script timeout)
and set `world(page).hung` on timeout. Let `PageHungError` through in `_press` instead of
treating it as a navigation. Wrap `_recheck_keyboard` (and `_recheck_vision`) in the stage
deadline, as the crawl stage does.

**N3 - Low - Screenshot size cap: `crop_regions` ignores width, and 12,000 x 12,000 is large**
(`src/accessagent/agents/imaging.py`)

`crop_regions` takes one full-page screenshot whenever `scrollHeight <= 12,000`, whatever the
width. That PNG is then base64-encoded and decoded into a canvas in the helper page.

*Reproduce (verified):* a page 60,000 px wide and 3,000 px tall: `full_page_screenshot` was cut
correctly (2.1 MB), but `crop_regions` took a full-width screenshot (**8.9 MB PNG, 180
Mpx**) for one 50 px crop. A noisy (incompressible) page makes this much larger, and a canvas
that size needs about 720 MB in the renderer. `full_page_screenshot` itself still allows
12,000 x 12,000 (144 Mpx) per page on disk.

*Suggested fix:* in `crop_regions`, use the single-screenshot path only when
`width * height` is under a pixel budget (e.g. 30 Mpx), and otherwise crop per element (that
path already exists). Cap `full_page_screenshot` by total pixels, or its width at the viewport
width, since the audit never needs more.

**N4 - Info - Smaller observations**

- `WorkerTimeBudget._used` drops a key only when that key is checked again, so keys of clients
  that never come back stay in memory (small, but unbounded with many IPv6 /64s; `RateLimiter`
  already has a purge for this).
- The guard's `httpx.AsyncClient` keeps its own cookie jar for the scan. The browser's own
  `Cookie` header is forwarded, so the jar is normally ignored; it is per scan, so this is not
  a leak between users.

### Re-checked and still sound

- The streamed guard still checks every redirect target before the browser follows it, drops
  hop-by-hop headers, does not use proxy settings from the environment (`trust_env=False`), and
  has a whole-response deadline (`asyncio.wait_for`), so a slow server cannot hold one of the 8
  slots for ever. DNS rebinding is unchanged (accepted).
- `NO_WEBRTC_JS` replaces the constructors (the page never gets the originals). The
  `contentWindow`/`contentDocument` getters are redefined non-configurable, so the page cannot
  put back the originals.
- The isolated world is created per document and re-created after navigation; `PageScriptError`
  is not retried; `grantUniveralAccess` is false (the misspelling is the real CDP parameter
  name).
- Retention cannot delete outside `DATA_DIR`: IDs come from the database, are matched against
  the scan-ID pattern, and the folder must resolve directly under the data folder.
- `limit_key` handles bracketed and IPv4-mapped addresses; `TRUSTED_PROXY_HOPS` falls back to
  the socket address when the header has fewer entries than expected.

### Summary

Five findings are fixed (1, 2, 3, 5, 7) and five are partly fixed (4, 6, 8, 9, 10). The fixes
introduced two Medium problems: N1 is the same "inflated in the server process" class as
finding 1, and N2 is the remaining way around finding 6. Both are small, local changes.

## Resolution of the re-check (2026-12-17)

Fixed by the author, one commit each, as suggested above. Each regression test was run against
the code *before* its fix and failed there (N1: 593 MiB peak; N2: the keyboard walk still running
after the timeout, and the verifier not stopping at its deadline; N3: a 60,008 x 3,108 px
screenshot; 8: a second /64 of the same /56 got its own limit; 7: two different messages;
N4: 1,001 keys kept). The full suite passed before each commit (324 tests at the end).

| # | Problem | Fix | Regression test | Commit |
|---|---------|-----|-----------------|--------|
| N1 | Compressed responses expand in memory before the size check | The guard reads raw bytes (`aiter_raw`) and decodes gzip/deflate itself (`_CappedDecoder`), never producing more than the remaining cap per step; other encodings are refused | `test_guard_streaming.py::test_compressed_responses_are_capped_while_decoding` (eight 100 MB gzip bombs, peak memory under 40 MiB), `::test_capped_decoder_*` | `e218692` |
| N2 | Verifier keyboard re-check can hang until the hard timeout | `press_key` puts the script timeout on every key press and marks the page hung; `_press` no longer hides `PageHungError` as a navigation; each page's re-test in the verifier is bounded by the fix/verify deadline; an empty timeout message no longer crashes the note | `test_hanging_page.py::test_keyboard_walk_stops_on_a_page_that_freezes_on_focus` (`focus_hang.html`), `::test_verify_stops_at_the_stage_deadline` | `3c2e39e` |
| N3 | Screenshot size: width ignored | `MAX_SCREENSHOT_PIXELS` (30 Mpx) for every screenshot: `crop_regions` uses one full-page shot only within the budget, `full_page_screenshot` and `crop_element` are cut to it | `test_retention.py::test_wide_page_screenshots_stay_within_the_pixel_budget` (`wide.html`) | `b200cbc` |
| 8 | IPv6 /64 too small | IPv6 clients are keyed by /56; a DEBUG log line ("Client address check") shows the socket address, `X-Forwarded-For` entries and chosen key for the deployment check (`docs/DEPLOY.md`, step 4) | `test_api_abuse.py::test_ipv6_clients_share_limits_per_56`, `::test_client_key_with_proxy_hops`, `::test_client_address_check_is_logged_at_debug_only` | `82638b2` |
| 7 | Two messages reveal whether an internal name exists | One public message for both cases | `test_api_abuse.py::test_refused_addresses_do_not_reveal_internal_dns` | `3520965` |
| N4 | `WorkerTimeBudget` keeps every key | Keys with nothing in the window are purged on each `add` | `test_api_abuse.py::test_worker_time_budget_forgets_clients_that_do_not_return` | `aad6605` |
| 10 | Three sentences overstated the code | `SECURITY.md` and `docs/THREAT_MODEL.md` (rows 1.12, 1.17, 2.4, 2.8, 2.9, 2.10) now describe the fixes above and the remaining limits | - (documentation) | this commit ("Correct security docs after the re-check fixes") |

**Still not fully fixed (documented in `SECURITY.md`, residual risks):**

- **6 (one worker):** the per-IP scan-time budget still lets one client use about half of the
  single worker and two clients all of it. This is inherent to one worker with a per-client
  budget; a busy deployment can lower `API_SCAN_SECONDS_PER_HOUR_PER_IP`. Row 2.9 is now marked
  *partly*.
- **8 (IPv6, proxies):** a customer with a /48 still has 256 /56 keys; the global limits and the
  daily LLM budget cap the total. The Hugging Face proxy check needs the real deployment; the
  steps are in `docs/DEPLOY.md`.
- **N4, cookie jar:** the guard's httpx client keeps a per-scan cookie jar. It is per scan and
  the browser's own `Cookie` header is forwarded, so no change was made.
