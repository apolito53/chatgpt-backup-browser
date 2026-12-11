"""Human-selected source messages, shared with the archive MCP."""
import time


def list_bookmarks(conn, snapshot='', limit=30, offset=0):
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("Invalid page.")
    join = """FROM bookmarks b JOIN chats c ON c.snapshot=b.snapshot AND c.id=b.chat
              JOIN nodes n ON n.snapshot=b.snapshot AND n.chat=b.chat AND n.id=b.node
              WHERE n.visible=1 AND (?='' OR b.snapshot=?)"""
    params = (snapshot, snapshot)
    total = conn.execute("SELECT count(*) " + join, params).fetchone()[0]
    rows = conn.execute("""SELECT b.*, c.title, n.role, n.created, substr(n.body,1,300) AS preview """
                        + join + " ORDER BY b.saved DESC,b.rowid DESC LIMIT ? OFFSET ?",
                        (*params, limit, offset))
    return {"items": [dict(r) for r in rows], "total": total}


def save(conn, snapshot, chat, node, note='', remove=False):
    if not isinstance(note, str) or len(note) > 1000:
        raise ValueError("The note can contain up to 1,000 characters.")
    keys = (snapshot, chat, node)
    if remove:
        conn.execute("DELETE FROM bookmarks WHERE snapshot=? AND chat=? AND node=?", keys)
    else:
        saved = conn.execute("""
            INSERT INTO bookmarks(snapshot, chat, node, note, saved)
            SELECT snapshot,chat,id,?,? FROM nodes WHERE snapshot=? AND chat=? AND id=? AND visible=1
            ON CONFLICT(snapshot,chat,node) DO UPDATE SET note=excluded.note, saved=excluded.saved
            """, (note.strip(), int(time.time()), *keys))
        if not saved.rowcount:
            raise LookupError("This message could not be located in the selected snapshot.")
    return {"saved": not remove}
