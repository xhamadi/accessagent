"""Serve the fixture site for manual testing: ``python tests/fixtures/serve_site.py [port]``.

Then, in another terminal:
``python -m accessagent scan http://127.0.0.1:8765/ --allow-localhost``
"""

from __future__ import annotations

import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import serve_site


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    ThreadingHTTPServer.allow_reuse_address = True
    with serve_site(port=port) as server:
        print(f"Fixture site running at {server.base_url}/  (Ctrl+C to stop)")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            print("Stopped.")


if __name__ == "__main__":
    main()
