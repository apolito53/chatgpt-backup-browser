"""Stream ChatGPT exports into one atomic, content-addressed SQLite snapshot."""

from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import codecs
import hashlib
import json
import os
import re
import sqlite3
import time
import zipfile
import zlib


_SHARD = re.compile(r"conversations-(\d+)\.json")
_META_LIMIT = 32 << 20
_CHUNK = 512 << 10
_CHAT_LIMIT = 64 << 20  # max decoded characters per conversation
_ASSET_LIMIT = 64 << 20  # max bytes served in a single response
_MEDIA = {".dat", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
          ".heic", ".heif", ".mp3", ".wav", ".ogg", ".m4a", ".mp4", ".webm", ".pdf"}


def _safe_member(name):
    return (isinstance(name, str) and not any(c in name for c in ("\\", ":", "\0"))
            and not any(p in ("", ".", "..") for p in name.split("/")))


def _disk_file(root, member):
    if not _safe_member(member):
        raise ValueError("Invalid export path.")
    path = (root / member).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise LookupError("Export file unavailable. Reimport the original folder to reconnect.")
    return path


@contextmanager
def _source(path):
    """Yield kind, member sizes and a binary opener. Never extract the ZIP."""
    if path.is_dir():
        files = {}
        for root, _, names in os.walk(path):
            for name in names:
                p = Path(root) / name
                member = p.relative_to(path).as_posix()
                if _safe_member(member) and not p.is_symlink() and p.is_file():
                    files[member] = p.stat().st_size
        yield "folder", files, lambda m: _disk_file(path, m).open("rb")
    elif not path.is_file():
        raise LookupError("Choose an existing export folder, ZIP, JSON or HTML file.")
    elif path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path, allowZip64=True) as archive:
            files = {}
            for info in archive.infolist():
                if info.is_dir():
                    continue
                member = info.filename
                if not _safe_member(member) or member in files:
                    raise ValueError("Unsafe or duplicate ZIP member.")
                files[member] = info.file_size
            yield "zip", files, archive.open
    elif path.suffix.lower() in (".json", ".html"):
        yield "file", {path.name: path.stat().st_size}, lambda m: path.open("rb")
    else:
        raise ValueError("Choose an export folder, ZIP, JSON or HTML file.")


def _metadata(opener, member):
    with opener(member) as f:
        raw = f.read(_META_LIMIT + 1)
    if len(raw) > _META_LIMIT:
        raise ValueError(f"Metadata is too large in {member}.")
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError(f"Invalid JSON in {member}.") from None
    if not isinstance(doc, dict):
        raise ValueError(f"Expected an object in {member}.")
    return doc


def _discover(kind, files, opener):
    """Prefer the manifest and fail on ambiguity or missing shards, never on a suffix match."""
    if kind == "file":
        return list(files), "", {}, {}
    roots = set()
    for member in files:
        name = member.rsplit("/", 1)[-1]
        if name in ("export_manifest.json", "conversations.json", "chat.html") or _SHARD.fullmatch(name):
            roots.add(member[:-len(name)])
    if not roots:
        raise ValueError("No conversation transcript found. Choose an extracted export or ZIP.")
    if len(roots) > 1 and "" not in roots:
        raise ValueError("Multiple backups found. Choose one export folder at a time.")
    prefix = "" if "" in roots else roots.pop()
    listed = {}
    if prefix + "export_manifest.json" in files:
        manifest = _metadata(opener, prefix + "export_manifest.json")
        for entry in manifest.get("export_files", []):
            name, size = entry["path"], entry["size_bytes"]
            if (not _safe_member(name) or type(size) is not int or not 0 <= size < 2**63
                    or prefix + name in listed):
                raise ValueError("Invalid file list in export_manifest.json.")
            listed[prefix + name] = size
        spec = manifest["logical_files"]["conversations.json"]
        names = spec["files"]
        if (not isinstance(names, list) or not names or
                any(not _safe_member(m) or not (m == "conversations.json" or _SHARD.fullmatch(m))
                    for m in names) or len(set(names)) != len(names) or
                spec.get("shard_count", len(names)) != len(names)):
            raise ValueError("Invalid transcript list in export_manifest.json.")
        parts = [prefix + name for name in names]
        for member in parts:
            if member not in files:
                raise ValueError(f"Missing transcript part {member}.")
            if listed and files[member] != listed.get(member):
                raise ValueError(f"Size mismatch for {member}. Restore the original file.")
    else:
        shards = sorted((int(m[1]), member) for member in files
                        if member.startswith(prefix) and (m := _SHARD.fullmatch(member[len(prefix):])))
        if shards:
            if prefix + "conversations.json" in files:
                raise ValueError("Both a single transcript and numbered parts found. Choose one export.")
            if [index for index, _ in shards] != list(range(len(shards))):
                raise ValueError("Numbered conversation files must be consecutive starting at 000.")
            parts = [member for _, member in shards]
        elif prefix + "conversations.json" in files:
            parts = [prefix + "conversations.json"]
        else:
            parts = [prefix + "chat.html"]
    alias_file = prefix + "conversation_asset_file_names.json"
    aliases = _metadata(opener, alias_file) if alias_file in files else {}
    return parts, prefix, listed, aliases


def _chunks(opener, part, size, digest):
    """Length framing prevents concatenation collisions across transcript parts."""
    digest.update(size.to_bytes(8, "big"))
    count = 0
    with opener(part) as f:
        while block := f.read(_CHUNK):
            count += len(block)
            digest.update(block)
            yield block
    if count != size:
        raise ValueError(f"Source changed during import of {part}. Please retry.")


def _characters(blocks):
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    for block in blocks:
        yield decoder.decode(block)
    yield decoder.decode(b"", final=True)


def _conversations(blocks, html):
    """Incremental array decoder. Retry incomplete JSON geometrically, not once per byte."""
    chunks = _characters(blocks)
    buf = next(chunks, "")
    if html:
        while not (marker := re.search(r"\bvar\s+jsonData\s*=\s*", buf)):
            if len(buf) > _META_LIMIT or not (extra := next(chunks, "")):
                raise ValueError("No embedded transcript. Choose the export folder instead.")
            buf += extra
        buf = buf[marker.end():]

    pos = 0

    def token():
        nonlocal pos, buf
        while True:
            while pos < len(buf) and buf[pos] in " \t\n\r":
                pos += 1
            if pos < len(buf):
                return buf[pos]
            pos = 0
            buf = next(chunks, "")
            if not buf:
                return ""

    if token() != "[":
        raise ValueError("Expected a JSON array of conversations.")
    pos += 1
    decoder = json.JSONDecoder()
    if token() == "]":
        raise ValueError("Transcript part contains no conversations.")
    while True:
        if token() != "{":
            raise ValueError("Expected a conversation object.")
        start = pos
        while True:
            try:
                obj, pos = decoder.raw_decode(buf, start)
                break
            except json.JSONDecodeError as exc:
                if len(buf) - start > _CHAT_LIMIT:
                    raise ValueError("Malformed or oversized conversation (64 Mi characters).") from exc
                target = max(1, len(buf) - start)
                extra = []
                while target > 0:
                    chunk = next(chunks, "")
                    if not chunk:
                        if extra:
                            break  # Retry once using the final partial batch.
                        raise ValueError("Incomplete or invalid transcript JSON.") from exc
                    extra.append(chunk)
                    target -= len(chunk)
                buf = buf[start:] + "".join(extra)
                start = 0
        if pos - start > _CHAT_LIMIT:
            raise ValueError("Conversation exceeds 64 Mi characters.")
        yield obj, buf[start:pos]
        separator = token()
        pos += 1
        if separator == "]":
            break
        if separator != ",":
            raise ValueError("Expected a comma or the end of the transcript.")
    if html:
        # Finish the stream, including any trailing viewer script, for the identity check.
        for _ in chunks:
            pass
    elif token():
        raise ValueError("Unexpected content after the transcript.")


def _string(value):
    return value if isinstance(value, str) else ""


def _date(value):
    return int(value) if isinstance(value, (int, float)) and 0 <= value < 253402300800 else None


def _body(content):
    if not isinstance(content, dict):
        return _string(content)
    if content.get("content_type") not in (None, "text", "multimodal_text", "code", "audio_transcription"):
        return ""
    parts = content.get("parts") or [content]
    pieces = []
    for part in parts:
        if isinstance(part, dict):
            part = part.get("text") or part.get("caption") or part.get("alt")
        if _string(part).strip():
            pieces.append(part)
    return "\n\n".join(pieces)


class _Assets:
    """Index pointers and exact file IDs only. Ambiguous names never select a random image."""

    def __init__(self, files, prefix, listed, aliases):
        self.index = {}
        self.matches = {}
        self.used = set()
        # Manifests can describe media not yet downloaded. Keep those references intact.
        for path, size in (files | listed).items():
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix):]
            p = PurePosixPath(relative)
            if p.suffix.lower() not in _MEDIA and not p.name.startswith(("file-", "file_")):
                continue
            name = _string(aliases.get(relative) or aliases.get(p.name)) or p.name
            name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").split("/")[-1]) or p.name
            self.index[relative] = (name, path, size)
            keys = {relative, p.name, p.stem}
            # Legacy exports include file-<id>-<original filename>.
            if m := re.match(r"(file[-_][a-zA-Z0-9]+)-", p.name):
                keys.add(m[1])
            for key in keys:
                if self.matches.setdefault(key, relative) != relative:
                    self.matches[key] = None

    def references(self, content, metadata):
        refs = []
        if isinstance(content, dict):
            for item in [content, *(content.get("parts") or [])]:
                if isinstance(item, dict) and item.get("asset_pointer"):
                    refs.append(item["asset_pointer"])
        for item in metadata.get("attachments") or []:
            if isinstance(item, dict):
                refs.append(item.get("id") or item.get("file_id") or item.get("asset_pointer"))
        found = set()
        for ref in refs:
            if not _string(ref):
                continue
            key = re.split(r"[?#]", ref, 1)[0].split("://", 1)[-1].lstrip("/")
            match = self.matches.get(key) or self.matches.get(key.rsplit("/", 1)[-1])
            if match:
                found.add(match)
        return sorted(found), any(refs)


def _tree(chat):
    mapping = chat.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("Not a conversation transcript. A message tree is missing.")
    children = defaultdict(list)
    for key, node in mapping.items():
        if not key or not isinstance(node, dict):
            raise ValueError("Invalid conversation node.")
        parent = node.get("parent") or None
        if parent and parent not in mapping:
            raise ValueError("Missing parent in conversation tree.")
        children[parent].append(key)
    queue = deque(children[None])
    order = []
    while queue:
        key = queue.popleft()
        order.append(key)
        queue.extend(children.get(key, ()))
    if len(order) != len(mapping):
        raise ValueError("Cycle in conversation tree.")
    leaves = [key for key in order if key not in children]
    if not chat.get("current_node") and len(leaves) != 1:
        raise ValueError("Cannot determine the selected branch without a current node.")
    current = chat.get("current_node") or leaves[0]
    if current not in mapping:
        raise ValueError("Selected conversation node is missing.")
    selected = set()
    key = current
    while key:
        selected.add(key)
        key = mapping[key].get("parent")
    return order, selected, current, len(leaves)


def _insert_chat(conn, snapshot, chat, raw, assets):
    chat_id = _string(chat.get("conversation_id") or chat.get("id"))
    if not chat_id:
        raise ValueError("Conversation ID is missing.")
    order, selected, current, branches = _tree(chat)
    nodes, links, new_assets = [], [], []
    preview = ""
    count = 0
    for ordinal, key in enumerate(order):
        node = chat["mapping"][key]
        msg = node.get("message") or {}
        role = _string((msg.get("author") or {}).get("role"))
        md = msg.get("metadata") or {}
        content = msg.get("content") or {}
        model = _string(md.get("resolved_model_slug") or md.get("model_slug")
                        or md.get("default_model_slug") or msg.get("model_slug"))
        body = _body(content)
        public = (role in ("user", "assistant") and msg.get("recipient") in (None, "", "all")
                  and not md.get("is_user_system_message")
                  and not md.get("is_visually_hidden_from_conversation"))
        refs, attached = assets.references(content, md) if public else ([], False)
        visible = public and (bool(body.strip()) or attached)
        if attached and not refs and not body.strip():
            body = "[Attachment unavailable]"
        if visible and key in selected:
            count += 1
            if not preview:
                preview = " ".join(body[:500].split())[:200] or "[Attachment]"
        nodes.append((snapshot, chat_id, key, node.get("parent") or None,
                      _string(msg.get("id")), role, model, _date(msg.get("create_time")),
                      body, key in selected, visible, ordinal))
        for asset in refs:
            if asset not in assets.used:
                new_assets.append((snapshot, asset, *assets.index[asset]))
                assets.used.add(asset)
            links.append((snapshot, chat_id, key, asset))
    conn.execute("""INSERT INTO chats
        (snapshot,id,title,created,updated,current,messages,branches,preview,raw)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(snapshot,id) DO UPDATE SET messages=excluded.messages,preview=excluded.preview""",
        (snapshot, chat_id, _string(chat.get("title")).strip() or "Untitled conversation",
         _date(chat.get("create_time")), _date(chat.get("update_time")), current, count,
         branches, preview, zlib.compress(raw.encode("utf-8"), level=1)))
    conn.executemany("""INSERT INTO nodes
        (snapshot,chat,id,parent,message_id,role,model,created,body,selected,visible,ordinal)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", nodes)
    conn.executemany("INSERT INTO assets (snapshot,id,name,member,size) VALUES (?,?,?,?,?)", new_assets)
    conn.executemany("INSERT INTO node_assets (snapshot,chat,node,asset) VALUES (?,?,?,?)", links)
    return count


def _build(conn, path, label, progress):
    with _source(path) as (kind, files, opener):
        parts, prefix, listed, aliases = _discover(kind, files, opener)
        assets = _Assets(files, prefix, listed, aliases)
        digest = hashlib.sha256()
        for number, part in enumerate(parts, 1):
            progress(f"Checking transcript {number} of {len(parts)}")
            for _ in _chunks(opener, part, files[part], digest):
                pass
        snapshot = digest.hexdigest()
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT * FROM snapshots WHERE id=?", (snapshot,)).fetchone()
        label = label.strip() or (existing["label"] if existing else path.name)
        conn.execute("""INSERT INTO snapshots
            (id,label,path,kind,imported_at,chats,messages,assets,parts)
            VALUES (?,?,?,?,?,0,0,0,?)
            ON CONFLICT(id) DO UPDATE SET label=excluded.label,path=excluded.path,
                kind=excluded.kind,imported_at=excluded.imported_at""",
            (snapshot, label, str(path), kind, int(time.time()), len(parts)))
        if existing:
            # Keep chats, annotations and review progress. Reconnect the media index in place.
            for table in ("node_assets", "assets", "nodes"):
                conn.execute(f"DELETE FROM {table} WHERE snapshot=?", (snapshot,))

        digest = hashlib.sha256()
        seen = set()
        messages = 0
        for number, part in enumerate(parts, 1):
            status = f"Indexing part {number} of {len(parts)}"
            progress(status)
            blocks = _chunks(opener, part, files[part], digest)
            within_part = 1
            try:
                for chat, raw in _conversations(blocks, part.lower().endswith(".html")):
                    chat_id = chat.get("conversation_id") or chat.get("id")
                    if chat_id in seen:
                        raise ValueError("Duplicate conversation ID.")
                    seen.add(chat_id)
                    messages += _insert_chat(conn, snapshot, chat, raw, assets)
                    within_part += 1
                    if len(seen) % 25 == 0:
                        progress(f"{status} · {len(seen):,} conversations")
            except (KeyError, AttributeError, TypeError, RecursionError, ValueError, sqlite3.IntegrityError) as e:
                detail = str(e) if isinstance(e, ValueError) and not isinstance(e, UnicodeError) else "Malformed transcript."
                raise ValueError(f"{part}, conversation {within_part}: {detail}") from e
        if digest.hexdigest() != snapshot:
            raise ValueError("Transcript changed during import. Please retry.")
        if existing and existing["assets"] > len(assets.used):
            raise ValueError("This copy is missing previously linked media. Reimport the complete backup.")
        conn.execute("UPDATE snapshots SET chats=?,messages=?,assets=? WHERE id=?",
                     (len(seen), messages, len(assets.used), snapshot))
        progress(f"Saving {len(seen):,} conversations")
        return dict(conn.execute("SELECT * FROM snapshots WHERE id=?", (snapshot,)).fetchone())


def import_archive(conn, source: str, label: str = "", progress=None) -> dict:
    """Import a ZIP, folder, JSON array or legacy chat.html. Callback exceptions cancel."""
    if not source or not str(source).strip():
        raise ValueError("Select a backup first.")
    if conn.in_transaction:
        raise ValueError("Import requires a connection with no transaction in progress.")
    path = Path(source).expanduser().resolve()
    try:
        result = _build(conn, path, label, progress or (lambda status: None))
        conn.commit()
        return result
    except BaseException as e:
        conn.rollback()
        if isinstance(e, (zipfile.BadZipFile, zlib.error, EOFError)):
            raise ValueError("Invalid or incomplete ZIP export.") from e
        if isinstance(e, (KeyError, TypeError, AttributeError)):
            raise ValueError("Invalid ChatGPT export metadata.") from e
        raise


def _mime(data):
    for header, mime in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
                         (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"), (b"BM", "image/bmp"),
                         (b"ID3", "audio/mpeg"), (b"OggS", "audio/ogg")):
        if data.startswith(header):
            return mime
    if data[:4] == b"RIFF":
        if data[8:12] == b"WEBP":
            return "image/webp"
        if data[8:12] == b"WAVE":
            return "audio/wav"
    if data[4:8] == b"ftyp":
        if data[8:12] in (b"avif", b"avis"):
            return "image/avif"
        if data[8:12] in (b"heic", b"heix"):
            return "image/heic"
    return "application/octet-stream"


def read_asset(conn, snapshot, asset):
    """Open only an indexed archive member. Unknown content is download-only."""
    row = conn.execute("""SELECT path,kind,member,size,name FROM snapshots s
        JOIN assets a ON s.id=a.snapshot WHERE s.id=? AND a.id=?""", (snapshot, asset)).fetchone()
    if not row:
        raise LookupError("Unknown attachment.")
    path, kind, member, size, name = row
    if not _safe_member(member) or kind not in ("folder", "zip"):
        raise ValueError("Invalid asset member.")
    if size > _ASSET_LIMIT:
        raise ValueError("Attachment exceeds the 64 MiB preview limit.")
    try:
        if kind == "zip":
            with zipfile.ZipFile(path, allowZip64=True) as archive:
                with archive.open(member) as f:
                    data = f.read(size + 1)
        else:
            with _disk_file(Path(path), member).open("rb") as f:
                data = f.read(size + 1)
    except (KeyError, OSError, zipfile.BadZipFile, EOFError, zlib.error) as exc:
        raise LookupError("Attachment unavailable. Reimport the original export to reconnect.") from exc
    if len(data) != size:
        raise LookupError("Attachment size changed. Reimport the original export to reconnect.")
    return data, _mime(data), name
