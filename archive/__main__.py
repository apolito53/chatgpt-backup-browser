import argparse
from contextlib import closing
import os
import sys
import webbrowser

from . import db, ingest


def main():
    parser = argparse.ArgumentParser(description="Nova Archive · local ChatGPT export browser")
    parser.add_argument("--import", dest="paths", action="append", type=str, default=[],
                        help="Index a folder, ZIP, conversations JSON or chat.html before opening")
    parser.add_argument("--index-only", action="store_true", help="Exit after indexing")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CHATGPT_BROWSER_PORT", "4173")))
    args = parser.parse_args()
    with closing(db.connect()) as conn:
        for path in args.paths:
            s = ingest.import_archive(conn, path, progress=lambda t: print(t, file=sys.stderr))
            print(f"{s['id']}   {s['chats']:,} chats · {s['messages']:,} messages · {s['assets']:,} files")
    if args.index_only:
        return
    from .server import Server
    try:
        server = Server(args.port)
    except OSError:  # Never navigate to an unrelated process on a busy port.
        server = Server(0)
    with server:
        print(f"Nova Archive is running at {server.origin}/  ·  Ctrl+C to quit", flush=True)
        if not args.no_browser:
            webbrowser.open(server.origin + "/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
