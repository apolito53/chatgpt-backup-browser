# Development

Run commands from the repository root. Use Python 3.11 or later with SQLite FTS5. The UI needs no Node runtime, bundler or CDN.

```sh
python -m archive --no-browser --port 0
python -m unittest discover -v
```

The core tests use temporary synthetic archives. The MCP round trip requires `python -m pip install -r requirements-mcp.txt`. For the end-to-end UI tests, install Playwright in your development environment and point `ARCHIVE_CHROMIUM` to a local Chromium executable. Tests for these optional dependencies skip when unavailable.

```sh
python -m pip install playwright
ARCHIVE_CHROMIUM=/usr/bin/chromium python -m unittest discover -v
```

## Where changes belong

- `archive/ingest.py` handles the manifest, streaming JSON, atomic snapshot replacement and lazy file access.
- `archive/db.py` owns schema, indexes and search triggers. Use a separate connection per request. Group multi-query reads in one transaction.
- `archive/reader.py` selects exact sources and computes reply paths through hidden nodes. The UI and MCP use these same functions.
- `archive/bookmarks.py`, `archive/review.py` and `archive/packet.py` hold the local handoff, progress and evidence logic.
- `archive/server.py` serves a fixed web directory on loopback. The UI uses same-origin POSTs with a per-process token. Keep archive text and filenames out of request URLs and treat them as untrusted input.
- `archive/mcp_server.py` exposes local stdio tools. Only the checkpoint tool changes local state. The archive never receives graph credentials.
- `web/` contains the browser source and local artwork. DM Sans and Fraunces are distributed with their OFL notices in `web/type/`.

Keep original backups, private indexes, quotes and screenshots of real data out of commits. The sample in `archive/sample.py` is fictional. Run the sample at desktop and mobile widths after navigation or CSS changes.

Update the README and the About dialog with visible workflow changes. Keep proposed features in [TODO.md](TODO.md). The standalone PowerShell helper in `scripts/Analyze-Backup.ps1` remains available for legacy single-file inspection.
