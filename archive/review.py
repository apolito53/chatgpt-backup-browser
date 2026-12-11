"""An explicit review cursor per snapshot and branch. No changes to source records."""

from hashlib import sha256
import json
import re
import time

from . import reader


def _next_chat(conn, snapshot, gaps_only):
    if gaps_only:
        return conn.execute("""
            SELECT chat FROM review_progress WHERE snapshot=? AND gap<>''
            ORDER BY saved,chat,leaf LIMIT 1
        """, (snapshot,)).fetchone()
    # A selected interior node is another possible end of a reading, just as
    # it is in reader.thread. Never scan message bodies to count open branches.
    return conn.execute("""
        SELECT c.id FROM chats c WHERE c.snapshot=? AND
          (SELECT count(*) FROM review_progress r WHERE r.snapshot=c.snapshot
           AND r.chat=c.id AND (r.done OR r.gap<>'')) <
          c.branches + EXISTS(SELECT 1 FROM nodes child WHERE child.snapshot=c.snapshot
                              AND child.chat=c.id AND child.parent=c.current)
        ORDER BY c.id LIMIT 1
    """, (snapshot,)).fetchone()


def _shared_prefix(conn, snapshot, chat, leaf, finished):
    """Skip only ancestors of fully read paths, never a sibling with the same message ID."""
    if not finished:
        return 0, ""
    path = {}
    covered = set(finished)
    for node, parent, visible in conn.execute("""
        SELECT id,parent,visible FROM nodes WHERE snapshot=? AND chat=? ORDER BY ordinal DESC
    """, (snapshot, chat)):
        path[node] = parent, visible
        if node in covered and parent:
            covered.add(parent)
    position, last = 0, ""
    while leaf:
        parent, visible = path[leaf]
        if visible and leaf in covered:
            position += 1
            last = last or leaf
        leaf = parent
    return position, last


def pending(conn, snapshot, limit, gaps_only):
    if not conn.execute("SELECT 1 FROM snapshots WHERE id=?", (snapshot,)).fetchone():
        raise LookupError("Snapshot not found")
    done, gaps = conn.execute("""
        SELECT coalesce(sum(done),0),coalesce(sum(gap<>''),0)
        FROM review_progress WHERE snapshot=?
    """, (snapshot,)).fetchone()
    report = {"snapshot": snapshot, "completed_branches": done, "deferred_branches": gaps}
    candidate = _next_chat(conn, snapshot, gaps_only)
    if not candidate:
        status = "no_gaps" if gaps_only else ("gaps_remain" if gaps else "complete")
        return {**report, "status": status}

    chat = candidate[0]
    progress = {r["leaf"]: r for r in conn.execute(
        "SELECT * FROM review_progress WHERE snapshot=? AND chat=?", (snapshot, chat))}
    finished = {key for key, r in progress.items() if r["done"]}
    available = reader.thread(conn, snapshot, chat, limit=1)["leaves"]
    if gaps_only:
        leaf = min((r for r in progress.values() if r["gap"]),
                   key=lambda r: (r["saved"], r["leaf"]))["leaf"]
    else:
        leaf = next(item["id"] for item in available if item["id"] not in finished and
                    (item["id"] not in progress or not progress[item["id"]]["gap"]))
    prior = progress.get(leaf)
    if prior:
        position, last = prior["position"], prior["last_node"]
    else:
        position, last = _shared_prefix(conn, snapshot, chat, leaf, finished)
    page = reader.thread(conn, snapshot, chat, leaf=leaf, limit=limit, offset=position)
    # Bind this acknowledgement to a precise immutable batch and prior state.
    # Reading, retrying a request or racing a second reviewer cannot skip ahead.
    material = [snapshot, chat, leaf, position, prior["saved"] if prior else None,
                [item["id"] for item in page["items"]], limit, gaps_only]
    digest = sha256(json.dumps(material).encode()).hexdigest()
    return {**report, "status": "pending", "chat": chat, "leaf": leaf,
            "token": f"{limit}.{int(gaps_only)}.{digest}", "last_reviewed_node": last,
            "gap": prior["gap"] if prior else "", "thread": page}


def acknowledge(conn, snapshot, token, gap):
    match = re.fullmatch(r"([1-9]|1[0-2])\.([01])\.[a-f0-9]{64}", token)
    if not match:
        raise ValueError("Invalid review token")
    conn.execute("BEGIN IMMEDIATE")
    try:
        report = pending(conn, snapshot, int(match[1]), match[2] == "1")
        if report.get("token") != token:
            raise ValueError("Stale review token. Fetch this snapshot's next batch again.")
        page = report["thread"]
        position = page["offset"]
        last = report["last_reviewed_node"]
        if not gap and page["items"]:
            position += len(page["items"])
            last = page["items"][-1]["id"]
        done = not gap and position == page["total"]
        chat, leaf = report["chat"], report["leaf"]
        conn.execute("""
            INSERT INTO review_progress(snapshot,chat,leaf,position,last_node,done,gap,saved)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(snapshot,chat,leaf) DO UPDATE SET
              position=excluded.position,last_node=excluded.last_node,done=excluded.done,
              gap=excluded.gap,saved=excluded.saved
        """, (snapshot, chat, leaf, position, last, done, gap, time.time_ns()))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"snapshot": snapshot, "chat": chat, "leaf": leaf, "position": position,
            "last_reviewed_node": last, "branch_done": done, "gap": gap}
