# Test fixture site

Served on 127.0.0.1 by `tests/conftest.py`. `{{BASE}}` in .txt/.xml files is replaced with the
server's base URL. Known content:

| Page | Purpose |
|------|---------|
| `/` (index.html) | image without alt (1.1.1); links to every case below; metadata-IP image (SSRF trap) |
| `about.html` | missing `lang` (3.1.1), low contrast text (1.4.3) |
| `contact.html` | input without label, button without name (4.1.2) |
| `sitemap-only.html` | only discoverable through sitemap.xml; no known bugs |
| `/old-page` | 302 redirect to `moved-target.html` |
| `/redirect-private` | 302 redirect to `http://10.255.255.1/` (must be blocked) |
| `/private/secret.html` | disallowed in robots.txt (must never be requested) |
| `/files/price-list.pdf` | non-HTML link (skipped by extension, never requested) |
| `https://external.invalid/` | off-site link (ignored) |
