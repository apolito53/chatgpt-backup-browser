# Nova Archive

Nova Archive is a local reader and MCP server for ChatGPT exports. Search the history, follow a different reply, bookmark an exchange, and cite the exact message in [Nova Memory](https://github.com/apolito53/nova-memory).

![The local reader with fictional conversations](docs/reader.png)

## Open the reader

Use **Python 3.11 or later** with SQLite FTS5. The reader uses only the Python standard library. It has no build step.

- **Windows** — double-click `START_BROWSER.vbs` or run `py -3 -m archive` in this folder.
- **Linux and macOS** — run `python3 -m archive` or `bash scripts/start.sh` in this folder.

Keep the terminal open while reading. Stop the server with Ctrl+C. It binds only to 127.0.0.1, uses port 4173 by default and prints the URL it chose. If the port is occupied, it chooses a free one. Use `--port` to set a preferred port and `--no-browser` to skip launching the browser.

Choose **Explore a sample** on first launch for an isolated fictional archive. Sample bookmarks disappear when the server closes. Choose **Import** to open your own export. The native file and folder buttons use Tk. You can always paste an absolute local path.

## Import a backup

Prefer the original ZIP (including ZIP64) or one extracted export folder. The importer reads the manifest, validates the listed transcript parts and byte counts, and processes one conversation at a time. Without a manifest, the importer accepts consecutive numbered parts beginning at 000, a legacy `conversations.json`, or the embedded transcript in an older `chat.html`. Opening one JSON file directly imports only that file. Modern `index.html` is a separate viewer.

Keep the source folder or ZIP available for attachments. The index records the manifest and filename mappings needed for linked files, including opaque `.dat` members. It reads files on demand. Attachment counts include linked files on alternate branches and can include files listed in the manifest that are missing from a partial copy. The preview limit is 64 MiB per file. The importer limits one conversation to 64 Mi decoded characters and each metadata document to 32 MiB.

To index multiple exports without opening a browser, run from the project root.

```sh
python3 -m archive --import "/path/to/older-export" --import "/path/to/recent-export.zip" --index-only
```

The index uses the SHA-256 digest of the ordered, length-prefixed transcript bytes as the snapshot ID. A later export can change the active branch without invalidating an older citation. Reimporting identical transcripts reconnects files while preserving bookmarks and review progress. Imports commit atomically. A failure or cancellation keeps the previous snapshot available.

## Find a moment

- Press **/** to search. Use quotation marks for a phrase. Choose **Messages** above the list for individual hits, or **Chats** for conversations matching a title or message.
- Narrow by speaker, reply model or inclusive UTC dates. Choose **Include alternate branches** to search edited or regenerated exchanges. The reader displays local dates and times.
- Use the branch menu to read a different ending. Explicit links stay attached to their source even when the search results change.
- Use the bookmark icon to leave a note for later review. The quotation icon copies a source, opens local link options or exports an exchange for a chat. The code icon downloads one raw conversation, including metadata omitted from normal reading.
- Paste a citation into **Memory** to resolve it across imported snapshots. The source identifies the original speaker, message ID when present, and a `nova-archive://` URI containing the snapshot, conversation and node. This URI works in Nova Archive even if the local port changes.

## Review with Nova Memory

[Connect the nine MCP tools](docs/MCP.md) to a local client. Start with `archive_snapshots`, then `archive_search` or `list_bookmarks`. Follow the right branch with `archive_thread`, verify the evidence, and use `archive_propose` to draft a sourced memory and optional graph relationship. A client connected to both servers can recall the existing graph keys and save the reviewed record through Nova Memory.

For a full pass, `archive_review` and `archive_checkpoint` track progress separately for each branch and snapshot. The Memory tab shows completed and deferred branches. Opening a message advances nothing.

Hosted chats cannot reach the local stdio process on their own. For a single moment, choose **Export for chat** in the citation menu. Check the private JSON and attach it to a chat with Nova Memory connected. It carries the chosen turn and up to four neighbors with citations.

## Local storage

The default index is `~/.nova-archive/atlas.sqlite3`. Set `NOVA_ARCHIVE_DB` to an absolute path to change it for both processes. SQLite stores unencrypted transcripts, raw conversation records, the search index, local source paths, bookmarks and review checkpoints. Leave room for the index and temporary transaction files. To back up the database, stop the browser server and MCP first, then copy the entire private database directory. The original exports remain necessary for media.

The reader makes no external requests. A connected client may send tool results to a model. Graph writes occur through Nova Memory. This repository contains a local application and should not be deployed as a public website.

See [development notes](docs/DEVELOPER_NOTES.md) for tests and [the backlog](docs/TODO.md) for potential follow-ups.
