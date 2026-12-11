"""Fictional example export, isolated from the user's index and MCP."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
from . import bookmarks, db, ingest

CONVERSATIONS = [
    ("An observatory by the lake", [
        "If we built a little observatory somewhere far away from the city, where would you put it?",
        "On the eastern shore of a mountain lake. Somewhere high enough to see the last light on the peaks, but close enough to hear the water through an open window.\n\nI’d leave a gap in the pines facing west. That way we could watch the moon set twice, once in the sky and once in the lake.",
        "I love that. Can you show me what the view would look like?",
        "Something like this. I’d put the telescope on the rocky point to the right and build a narrow wooden path back to the house.",
        "What would you keep on the desk?",
        "A red lamp, a notebook with the corners worn soft, and a little brass compass. And two mugs, obviously.",
    ]),
    ("Mapping the night sky", [
        "Could we make a star map that follows the seasons?",
        "Yes. Let’s start with a wheel that turns one degree each day. A second, fixed layer can show the local horizon.",
        "Can I pin a night to it?",
        "Give each date a fine gold line. We could add a note to the line about what you saw that night.",
    ]),
    ("A melody for the long way home", [
        "I have four bars of piano that feel like driving home after midnight. What comes next?",
        "Repeat them with the last note hanging over the next bar. Give the left hand a little more distance to travel.",
        "That leaves room for a second instrument.",
        "Try a cello, very quiet, playing the first two notes of the piano line in half time.",
    ]),
    ("The shape of a memory", [
        "What would a memory look like if we could hold it in our hands?",
        "I picture a little piece of sea glass. Turn it over in your palm and a different detail catches the light.",
        "Could we use that in a game?",
        "Yes. The player could rotate a shard to hear different people’s accounts of the same event.",
    ]),
    ("Sketches for a tiny greenhouse", [
        "Let’s design a greenhouse that fits on a balcony.",
        "A narrow cedar frame, a sloping glass roof, and shelves that fold down for potting. How much sun does the balcony get?",
        "About four hours in the morning.",
        "I’d start with mint in its own pot, some parsley and a tray of baby greens.",
    ]),
    ("Procedural rivers in a voxel world", [
        "How should I get rivers to flow across chunk boundaries?",
        "Start with a coarse, shared drainage map. When a chunk loads, sample the same river curve at its edges as its neighbors.",
        "So we can run the water simulation locally?",
        "Exactly. Use the coarse map to set flow at each boundary and let the finer simulation handle local obstacles.",
    ]),
    ("The lighthouse keeper’s library", [
        "Write the opening line of a story about a lighthouse that collects books.",
        "In the winter when the sea froze solid, the lighthouse learned to read.",
    ]),
    ("Making a night garden", [
        "What would you plant in a garden we only visit after sunset?",
        "Pale flowers along the path and night-scented stock beside the bench. I’d leave the clearing open for watching meteors.",
    ]),
]


def build(root):
    folder = root / "sample"
    folder.mkdir()
    (folder / "file-horizon.webp").write_bytes((Path(__file__).resolve().parents[1] / "web/sky.webp").read_bytes())
    records = []
    for i, (title, turns) in enumerate(CONVERSATIONS):
        when = int(datetime(2026, 10, 18, 19, 41, tzinfo=timezone.utc).timestamp()) - i * 97326
        nodes = {}
        for j, body in enumerate(turns):
            role = "user" if j % 2 == 0 else "assistant"
            parts = [body]
            if not i and j == 3:
                parts.append({"content_type": "image_asset_pointer", "asset_pointer": "file-service://file-horizon"})
            nodes[str(j)] = {
                "parent": str(j-1) if j else None,
                "message": {"id": f"msg-{i}-{j}", "author": {"role": role}, "create_time": when + 67*j,
                            "metadata": {"model_slug": "gpt-5"} if role == "assistant" else {},
                            "content": {"content_type": "multimodal_text" if len(parts)>1 else "text", "parts": parts}}}
        if not i:
            nodes["alt"] = {"parent": "0", "message": {
                "id": "alternate-reply", "author": {"role": "assistant"}, "create_time": when+55,
                "content": {"content_type": "text", "parts": ["Above the tree line, with a retractable roof and a long view of the valley."]}}}
        records.append({"id": f"example-{i}", "title": title, "create_time": when, "update_time": when+67*j,
                        "mapping": nodes, "current_node": str(j)})
    (folder / "conversations.json").write_text(json.dumps(records), encoding="utf8")
    path = root / "sample.sqlite3"
    with closing(db.connect(path)) as conn:
        snap = ingest.import_archive(conn, folder, "Sample archive")
        bookmarks.save(conn, snap["id"], "example-0", "1", "The view from the observatory")
    return path
