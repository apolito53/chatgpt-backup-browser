"""Shared, user-local index. Readers keep their previous snapshot during an import."""
import os
from pathlib import Path
import sqlite3

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS snapshots(
    id TEXT PRIMARY KEY, label TEXT, path TEXT, kind TEXT, imported_at INTEGER,
    chats INTEGER, messages INTEGER, assets INTEGER, parts INTEGER
);
CREATE TABLE IF NOT EXISTS chats(
    snapshot TEXT REFERENCES snapshots(id) ON DELETE CASCADE, id TEXT, title TEXT,
    created INTEGER, updated INTEGER, current TEXT, messages INTEGER, branches INTEGER,
    preview TEXT, raw BLOB, PRIMARY KEY(snapshot,id)
);
CREATE TABLE IF NOT EXISTS nodes(
    rowid INTEGER PRIMARY KEY, snapshot TEXT, chat TEXT, id TEXT, parent TEXT,
    message_id TEXT, role TEXT, model TEXT, created INTEGER, body TEXT,
    selected INTEGER, visible INTEGER, ordinal INTEGER, UNIQUE(snapshot,chat,id),
    FOREIGN KEY(snapshot,chat) REFERENCES chats(snapshot,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS assets(
    snapshot TEXT REFERENCES snapshots(id) ON DELETE CASCADE, id TEXT,
    name TEXT, member TEXT, size INTEGER, PRIMARY KEY(snapshot,id)
);
CREATE TABLE IF NOT EXISTS node_assets(
    snapshot TEXT, chat TEXT, node TEXT, asset TEXT,
    PRIMARY KEY(snapshot,chat,node,asset),
    FOREIGN KEY(snapshot,chat) REFERENCES chats(snapshot,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS bookmarks(
    snapshot TEXT, chat TEXT, node TEXT, note TEXT NOT NULL, saved INTEGER NOT NULL,
    PRIMARY KEY(snapshot,chat,node),
    FOREIGN KEY(snapshot,chat) REFERENCES chats(snapshot,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS review_progress(
    snapshot TEXT, chat TEXT, leaf TEXT, position INTEGER NOT NULL, last_node TEXT NOT NULL,
    done INTEGER NOT NULL, gap TEXT NOT NULL, saved INTEGER NOT NULL,
    PRIMARY KEY(snapshot,chat,leaf),
    FOREIGN KEY(snapshot,chat) REFERENCES chats(snapshot,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS recent ON chats(snapshot, updated DESC, id);
CREATE INDEX IF NOT EXISTS sequence ON nodes(snapshot,chat,ordinal);
CREATE INDEX IF NOT EXISTS children ON nodes(snapshot,chat,parent);
CREATE INDEX IF NOT EXISTS chronology ON nodes(snapshot,created DESC,chat,id) WHERE visible=1;
CREATE INDEX IF NOT EXISTS models ON nodes(snapshot,model) WHERE visible=1;
CREATE INDEX IF NOT EXISTS media ON node_assets(snapshot,asset,chat,node);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    body, title, tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS index_visible AFTER INSERT ON nodes WHEN new.visible=1 BEGIN
    INSERT INTO search_index(rowid,body,title)
    VALUES (new.rowid, new.body, (SELECT title FROM chats WHERE snapshot=new.snapshot AND id=new.chat));
END;
CREATE TRIGGER IF NOT EXISTS remove_visible AFTER DELETE ON nodes WHEN old.visible=1 BEGIN
    DELETE FROM search_index WHERE rowid=old.rowid;
END;
PRAGMA user_version=1;
COMMIT;
"""


def connect(path=None):
    path = Path(path or os.environ.get("NOVA_ARCHIVE_DB") or "~/.nova-archive/atlas.sqlite3").expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if str(path) != ":memory:" and not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            conn.executescript(_SCHEMA)
        elif version != 1:
            raise RuntimeError("Unknown archive schema. Open this index with the matching app version.")
        return conn
    except BaseException:
        conn.close()
        raise
