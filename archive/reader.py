"""Read a specific immutable export. No query resolves an ID against another snapshot."""

import json
import re
import unicodedata
import zlib
from datetime import date, datetime, timezone
from urllib.parse import quote


def _page(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("offset must be a non-negative integer")


def _one(conn, sql, args, what):
    row = conn.execute(sql, args).fetchone()
    if row is None:
        raise LookupError(f"{what} not found")
    return row


def _snapshot(conn, snapshot):
    _one(conn, "SELECT 1 FROM snapshots WHERE id=?", (snapshot,), "Snapshot")


def snapshots(conn):
    return [dict(row) for row in conn.execute("""
        SELECT id,label,kind,imported_at,chats,messages,assets,parts
        FROM snapshots ORDER BY imported_at DESC, rowid DESC
    """)]


def _midnight(day):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
        raise ValueError("Use YYYY-MM-DD for dates")
    return (date.fromisoformat(day) - date(1970, 1, 1)).days * 86400


def _filters(snapshot, query, role, model, after, before, all_branches, titles):
    """Build nested quoted FTS terms. No user text enters SQL or FTS syntax."""
    if role not in ("", "user", "assistant"):
        raise ValueError("Use user, assistant, or an empty role")
    if not isinstance(all_branches, bool):
        raise ValueError("all_branches must be a boolean")
    if len(query) > 512 or "\x00" in query:
        raise ValueError("Use a query of at most 512 characters without NULs")
    params = {"snapshot": snapshot}
    conditions = ["n.snapshot=:snapshot", "n.visible=1"]
    if not all_branches:
        conditions.append("n.selected=1")
    for key, value in (("role", role), ("model", model)):
        if value:
            conditions.append(f"n.{key}=:{key}")
            params[key] = value
    if after:
        params["after"] = _midnight(after)
        conditions.append("n.created>=:after")
    if before:
        params["before"] = _midnight(before) + 86400
        conditions.append("n.created<:before")
        if after and params["before"] <= params["after"]:
            raise ValueError("after must not exceed before")

    # unicode61 drops stand-alone emoji and punctuation. Preserve these terms
    # as literal substrings rather than returning every record or none.
    tokens = re.findall(r'"[^"]*"?|[^\s"]+', query)
    terms = [term for token in tokens if (term := token.strip('"').strip())]
    if query.strip() and not terms:
        raise ValueError("Enter a word or phrase to search")
    if len(terms) > 64:
        raise ValueError("Use at most 64 terms")
    phrases = []
    for i, word in enumerate(terms):
        if any(c.isalnum() or unicodedata.category(c) == "Co" for c in word):
            phrases.append(f'"{word}"')
        else:
            params[f"lit{i}"] = word
            condition = f"instr(n.body,:lit{i})"
            if titles:
                condition += f" OR instr(c.title,:lit{i})"
            conditions.append(f"({condition})")
    source = "nodes n"
    order = "n.created DESC,n.chat,n.id"
    if phrases:
        expr = " AND ".join(phrases)
        params["fts"] = expr if titles else f"body : ({expr})"
        source = "search_index CROSS JOIN nodes n ON n.rowid=search_index.rowid"
        conditions.append("search_index MATCH :fts")
        order = "search_index.rank," + order
    if titles and len(phrases) < len(terms):
        source += " CROSS JOIN chats c ON c.snapshot=n.snapshot AND c.id=n.chat"
    return f"FROM {source} WHERE " + " AND ".join(conditions), order, params


def _snippets(conn, items, params):
    """Only materialize snippets for the resulting page, never all matching bodies."""
    if not items:
        return
    rows = {item.pop("rid"): item for item in items}
    placeholders = ",".join("?" for _ in rows)
    if "fts" in params:
        result = conn.execute(f"""
            SELECT rowid,snippet(search_index,0,'','','…',32) FROM search_index
            WHERE rowid IN ({placeholders}) AND search_index MATCH ?
        """, (*rows, params["fts"]))
    elif "lit0" in params:
        result = conn.execute(f"""
            SELECT rowid,substr(body,max(1,instr(body,?)-120),300)
            FROM nodes WHERE rowid IN ({placeholders})
        """, (params["lit0"], *rows))
    else:
        result = conn.execute(f"""
            SELECT rowid,substr(body,1,300) FROM nodes WHERE rowid IN ({placeholders})
        """, tuple(rows))
    for rowid, text in result:
        rows[rowid]["preview"] = " ".join(text[:400].split()) or "Attachment"


def browse(conn, snapshot, query="", role="", model="", after="", before="",
           all_branches=False, limit=30, offset=0):
    """Return chats by last update, linking each hit to its best matching node."""
    _page(limit, offset)
    _snapshot(conn, snapshot)
    where, order, params = _filters(snapshot, query, role, model, after, before, all_branches, True)
    if not (query.strip() or role or model or after or before):
        total = conn.execute("SELECT count(*) FROM chats WHERE snapshot=?", (snapshot,)).fetchone()[0]
        items = conn.execute("""
            SELECT id,title,created,updated,messages,branches,preview,'' AS match
            FROM chats WHERE snapshot=? ORDER BY updated DESC,id LIMIT ? OFFSET ?
        """, (snapshot, limit, offset))
        return {"items": [dict(r) for r in items], "total": total}

    params.update(limit=limit, offset=offset)
    total = conn.execute("SELECT count(DISTINCT n.chat) " + where, params).fetchone()[0]
    # Partition *before* pagination, so a prolific thread never displaces others.
    items = [dict(r) for r in conn.execute(f"""
        WITH hits AS (
            SELECT n.rowid AS rid,n.chat,n.id,
                   row_number() OVER (PARTITION BY n.chat ORDER BY {order}) AS choice
            {where}
        )
        SELECT c.id,c.title,c.created,c.updated,c.messages,c.branches,
               h.rid,h.id AS match
        FROM hits h JOIN chats c ON c.snapshot=:snapshot AND c.id=h.chat
        WHERE h.choice=1 ORDER BY c.updated DESC,c.id LIMIT :limit OFFSET :offset
    """, params)]
    _snippets(conn, items, params)
    return {"items": items, "total": total}


def search(conn, snapshot, query="", role="", model="", after="", before="",
           all_branches=False, limit=30, offset=0):
    """Search message text, without generating false source hits from chat titles."""
    _page(limit, offset)
    _snapshot(conn, snapshot)
    where, order, params = _filters(snapshot, query, role, model, after, before, all_branches, False)
    params.update(limit=limit, offset=offset)
    total = conn.execute("SELECT count(*) " + where, params).fetchone()[0]
    items = [dict(row) for row in conn.execute(f"""
        SELECT n.chat,n.id,n.role,n.model,n.created,n.selected,n.rowid AS rid,
               (SELECT c.title FROM chats c WHERE c.snapshot=n.snapshot AND c.id=n.chat) AS title
        {where} ORDER BY {order} LIMIT :limit OFFSET :offset
    """, params)]
    _snippets(conn, items, params)
    return {"items": items, "total": total}


def _messages(conn, snapshot, chat, ids):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    args = (snapshot, chat, *ids)
    by_id = {r["id"]: dict(r, assets=[]) for r in conn.execute(f"""
        SELECT id,parent,message_id,role,model,created,body,selected FROM nodes
        WHERE snapshot=? AND chat=? AND visible=1 AND id IN ({marks})
    """, args)}
    if len(by_id) != len(ids):
        raise LookupError("Visible message not found in this conversation")
    for node, asset, name, size in conn.execute(f"""
        SELECT j.node,a.id,a.name,a.size FROM node_assets j
        JOIN assets a ON a.snapshot=j.snapshot AND a.id=j.asset
        WHERE j.snapshot=? AND j.chat=? AND j.node IN ({marks}) ORDER BY j.node,a.id
    """, args):
        by_id[node]["assets"].append({"id": asset, "name": name, "size": size})
    return [by_id[key] for key in ids]


def _previews(conn, snapshot, chat, ids):
    names = {}
    for start in range(0, len(ids), 200):
        page = ids[start:start + 200]
        marks = ",".join("?" for _ in page)
        for key, body in conn.execute(f"""
            SELECT id,substr(body,1,140) FROM nodes
            WHERE snapshot=? AND chat=? AND id IN ({marks})
        """, (snapshot, chat, *page)):
            names[key] = " ".join(body.split()) or "Attachment"
    return names


def thread(conn, snapshot, chat, node="", leaf="", limit=60, offset=0):
    """Resolve a branch using parent links, including invisible transport nodes."""
    _page(limit, offset)
    info = dict(_one(conn, """
        SELECT id,title,created,updated,current,messages,branches FROM chats WHERE snapshot=? AND id=?
    """, (snapshot, chat), "Conversation"))
    current = info["current"]
    # The importer's ordinal is topological. Determine whether each branch
    # contains the requested node and its last visible ancestor in one pass.
    parent = {}
    last = {}
    descendants = set()
    for key, prev, visible in conn.execute("""
        SELECT id,parent,visible FROM nodes WHERE snapshot=? AND chat=? ORDER BY ordinal
    """, (snapshot, chat)):
        if prev and prev not in parent:
            raise ValueError("Invalid branch ancestry")
        parent[key] = prev
        last[key] = key if visible else last.get(prev)
        if node and (key == node or prev in descendants):
            descendants.add(key)

    if node and last.get(node) != node:
        raise LookupError("Visible message not found in this conversation")
    if parent and current not in parent:
        raise LookupError("Selected branch not found")
    interior = set(parent.values())
    tips = [key for key in parent if key not in interior or key == current]
    if leaf and leaf not in tips:
        raise LookupError("Branch not found in this conversation")
    chosen = leaf or current
    if node and chosen not in descendants:
        if leaf:
            raise ValueError("Message is outside the requested branch")
        chosen = next(key for key in tips if key in descendants)
    latest = list(dict.fromkeys(last[key] for key in tips if last[key]))
    previews = _previews(conn, snapshot, chat, latest)
    leaves = [{"id": key, "preview": previews.get(last[key], "Empty branch"),
               "selected": key == current} for key in tips]
    leaves.sort(key=lambda item: not item["selected"])

    path = []
    cursor = chosen
    while cursor:
        if last[cursor] == cursor:
            path.append(cursor)
        cursor = parent[cursor]
    path.reverse()
    if node:
        offset = max(0, min(path.index(node) - limit // 2, len(path) - limit))
    items = _messages(conn, snapshot, chat, path[offset:offset + limit])
    return dict(info, leaf=chosen, leaves=leaves, items=items, total=len(path), offset=offset)


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def citation(conn, snapshot, chat, node):
    """Keep the complete locator and speaker even for a very long title."""
    title = _one(conn, "SELECT title FROM chats WHERE snapshot=? AND id=?",
                 (snapshot, chat), "Conversation")[0]
    message, = _messages(conn, snapshot, chat, [node])
    uri = "nova-archive://" + "/".join(quote(key, safe="") for key in (snapshot, chat, node))
    when = "undated"
    if message["created"] is not None:
        when = datetime.fromtimestamp(message["created"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    start = f"{message['role']} • {when} • "
    end = " • " + uri
    if message["message_id"]:
        end = " • message " + message["message_id"] + end
    available = 480 - _units(start + end)
    if available < 1:
        raise ValueError("Source identifiers exceed Nova Memory's citation limit")
    label = " ".join(title.split())
    if _units(label) > available:
        label = label.encode("utf-16-le")[:(available - 1) * 2].decode("utf-16-le", "ignore") + "…"
    return {"source": start + label + end, "uri": uri, "title": title, "message": message}


def raw_chat(conn, snapshot, chat):
    raw = _one(conn, "SELECT raw FROM chats WHERE snapshot=? AND id=?",
               (snapshot, chat), "Conversation")[0]
    return json.loads(zlib.decompress(raw))


def gallery(conn, snapshot, limit=60, offset=0):
    """One asset per row with a stable, preferably selected, message backlink."""
    _page(limit, offset)
    _snapshot(conn, snapshot)
    source = """
        FROM node_assets j JOIN nodes n ON n.snapshot=j.snapshot AND n.chat=j.chat AND n.id=j.node
        JOIN assets a ON a.snapshot=j.snapshot AND a.id=j.asset
        WHERE j.snapshot=? AND n.visible=1 AND a.member<>''
    """
    total = conn.execute("SELECT count(DISTINCT j.asset) " + source, (snapshot,)).fetchone()[0]
    rows = conn.execute(f"""
        WITH candidates AS (
            SELECT a.id,a.name,a.size,j.chat,j.node,n.created,
                   row_number() OVER (PARTITION BY j.asset
                       ORDER BY n.selected DESC,n.created DESC,j.chat,j.node) AS choice
            {source}
        )
        SELECT id,name,size,chat,node FROM candidates WHERE choice=1
        ORDER BY created DESC,id LIMIT ? OFFSET ?
    """, (snapshot, limit, offset))
    return {"items": [dict(r) for r in rows], "total": total}


def models(conn, snapshot):
    _snapshot(conn, snapshot)
    return [r[0] for r in conn.execute("""
        SELECT DISTINCT model FROM nodes WHERE snapshot=? AND visible=1 AND model<>'' ORDER BY model
    """, (snapshot,))]
