"""Private query grants, short-lived host proofs and immutable page checkpoints.

This store is independent of both dispatch ledgers. Checkpoints hold digests,
stream order and fragment offsets. No event text, tool inputs or log paths.
"""

from contextlib import contextmanager, closing
import hashlib
import json
from collections import deque
from pathlib import Path
import re
import secrets
import sqlite3
import time
import zlib

from codex_paths import codex_home, monitor_connection

TTL = 3600
MAX_PAGE = 256 * 1024
DEFAULT = dict(scope="chat", project="", full=False, children=False, revision="initial")


class Refused(ValueError):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()[:32]


@contextmanager
def store():
    folder = codex_home() / "monitor-session-query"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "query.sqlite"
    if path.resolve() != path or path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise Refused("unsafe_store")
    with closing(sqlite3.connect(path, timeout=0.6)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS grants(target TEXT PRIMARY KEY, policy TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS tokens(id TEXT PRIMARY KEY, expires INTEGER, value BLOB)")
        yield db


def settings(change=None):
    """The only writer is the app-only settings endpoint."""
    with store() as db:
        if change:
            if not isinstance(change, dict) or set(change) - {
                "target",
                "scope",
                "project",
                "full",
                "children",
                "revision",
            }:
                raise Refused("invalid_settings")
            target = change.get("target")
            rule = {**DEFAULT, **change}
            if (
                target not in ("host", "worker")
                or rule["scope"] not in ("chat", "project", "all", "off")
                or not all(type(rule[k]) is bool for k in ("full", "children"))
            ):
                raise Refused("invalid_settings")
            project = ""
            if rule["scope"] == "project":
                if not isinstance(rule["project"], str) or len(rule["project"]) > 1024:
                    raise Refused("invalid_project")
                root = Path(rule["project"])
                if not root.is_absolute() or not root.is_dir():
                    raise Refused("invalid_project")
                project = str(root.resolve())
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT policy FROM grants WHERE target=?", (target,)).fetchone()
            revision = json.loads(prior[0])["revision"] if prior else "initial"
            if "revision" in change and rule["revision"] != revision:
                raise Refused("settings_changed")
            rule.pop("target")
            rule.update(project=project, revision=secrets.token_hex(12))
            if rule["scope"] == "off":
                rule.update(full=False, children=False)
            db.execute("INSERT OR REPLACE INTO grants VALUES(?,?)", (target, encode(rule)))
        return {
            **dict(host=DEFAULT.copy(), worker=DEFAULT.copy()),
            **{k: json.loads(v) for k, v in db.execute("SELECT * FROM grants")},
        }


def save(key, value, ttl=TTL):
    packed = zlib.compress(encode(value).encode(), 1)
    if len(packed) > 8 << 20:
        raise Refused("narrow_query")
    with store() as db:
        db.execute("DELETE FROM tokens WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO tokens VALUES(?,?,?)", (key, int(time.time()) + ttl, packed))
        # Evict older checkpoints before either count or disk space grows
        # without bound. Pending hook proofs have their own short TTL.
        count, size = db.execute("SELECT count(*),sum(length(value)) FROM tokens").fetchone()
        if count > 4096 or size > 64 << 20:
            db.execute(
                """DELETE FROM tokens WHERE rowid IN (
                SELECT rowid FROM tokens WHERE id LIKE 'v1.%' AND id<>?
                ORDER BY rowid LIMIT 256)""",
                (key,),
            )


def load(key, once=False):
    with store() as db:
        if once:
            db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT value FROM tokens WHERE id=? AND expires>?", (key, int(time.time()))
        ).fetchone()
        if not row:
            raise Refused("host_binding_required" if once else "cursor_expired")
        if once:
            db.execute("DELETE FROM tokens WHERE id=?", (key,))
    return json.loads(zlib.decompress(row[0]))


def attest(event, fields, server):
    import event_followup
    import followup_hook
    import routing
    from session_query import options

    followup_hook.use_server_home()
    owner = routing.identity(event["conversationId"])
    status, folder = event_followup.host_state(owner)
    if (
        not status
        or not folder
        or Path(event.get("artifactDirectoryPath") or "").resolve() != folder.resolve()
    ):
        raise Refused("host_binding_required")
    proof = "proof." + secrets.token_hex(24)
    save(proof, [owner, server, digest(options(fields))], 120)
    return proof


def verify(proof, args):
    if not isinstance(proof, str) or not re.fullmatch(r"proof\.[a-f0-9]{48}", proof):
        raise Refused("host_binding_required")
    owner, server, check = load(proof, True)
    root = Path(__file__).resolve().parent
    config = root / "mcp_config.json"
    name = monitor_connection(json.loads(config.read_bytes())) if config.is_file() else "monitor"
    if check != digest(args) or server != root.name + "_" + name:
        raise Refused("host_binding_required")
    return owner


def resume(args, identities, revision):
    binding = digest(
        [revision, {k: v for k, v in args.items() if k not in ("limit", "max_chars", "cursor", "seq")}]
    )
    token = args["cursor"]
    if not token:
        return dict(binding=binding, identity=identities[0], streams={}, order=[], focus="", seq=args["seq"])
    if not re.fullmatch(r"v1\.[a-f0-9]{48}(?:\.[a-f0-9]{32})?", token):
        raise Refused("cursor_expired")
    key, _, focus = token[3:].partition(".")
    checkpoint = load("v1." + key)
    if checkpoint["binding"] != binding or checkpoint["identity"] not in identities:
        raise Refused("cursor_mismatch")
    args["seq"] = checkpoint.get("seq")
    if focus:
        if focus not in checkpoint["streams"] or checkpoint["focus"] not in ("", focus):
            raise Refused("cursor_mismatch")
        checkpoint["focus"] = focus
    return checkpoint


def pending(stream, pos, args):
    events = stream.pop("_events", [])
    if stream.get("error") == "ambiguous_turn" and pos["seen"]:
        stream["error"] = "resync_required"
    if stream.get("error"):
        return []
    indexed = {e["id"]: digest(e) for e in events}
    if not pos["seen"].keys() <= indexed.keys() or (
        pos.get("end") and not pos["end"].keys() <= indexed.keys()
    ):
        stream["error"] = "resync_required"
        return []
    if args["range"] == "full":
        fence = pos.setdefault("end", indexed)
        if any(indexed[k] != v for k, v in fence.items()):
            stream["error"] = "resync_required"
            return []
        events = [e for e in events if e["id"] in fence]
    fragment = pos.get("fragment")
    if fragment and indexed.get(fragment["id"]) != fragment["version"]:
        stream["error"] = "resync_required"
        return []
    todo = [(e, indexed[e["id"]]) for e in events if pos["seen"].get(e["id"]) != indexed[e["id"]]]
    if fragment:
        todo.sort(key=lambda pair: pair[0]["id"] != fragment["id"])
    return todo


def paginate(streams, state, args, warnings, check):
    """Rotate before spending the next page. Only commit returned content."""
    token = "v1." + secrets.token_hex(24)
    positions = state["streams"]
    order = [k for k in state["order"] if k in streams]
    known = set(order)
    order.extend(k for k in streams if k not in known)
    page = dict(
        sessions=[], next_cursor=token, has_more=False, partial=bool(warnings), warnings=sorted(set(warnings))
    )
    work = {}
    used = len(encode(page).encode()) + 128
    remaining, limit = args["max_chars"], args["limit"]
    postponed = []
    paged_metadata = state.get("paged_metadata", False) and len(order) > 1
    source_errors = False
    for key in order:
        check()
        stream = streams[key]
        pos = positions.setdefault(key, dict(seen={}))
        todo = pending(stream, pos, args)
        stream.update(events=[], truncated=True, next_cursor=token + "." + key)
        # A few long histories can also fill the page with metadata alone.
        # Do not rotate unchanged records (even errors) indefinitely. A
        # focused cursor still returns its own record, including its error.
        signature = digest({k: v for k, v in stream.items() if k not in ("next_cursor", "events")})
        if stream.get("error"):
            source_errors = True
            page["partial"] = True
        if (not todo and pos.get("metadata") == signature
                and (paged_metadata or (len(order) > 100 and not stream.get("error")))):
            continue
        cost = len(encode(stream).encode()) + 8
        if used + cost > MAX_PAGE // 2 and page["sessions"]:
            postponed.append(key)
            continue
        if cost > MAX_PAGE // 2:
            raise Refused("narrow_query")
        pos["metadata"] = signature
        page["sessions"].append(stream)
        used += cost
        if todo:
            work[key] = deque(todo)
        elif not stream.get("error"):
            stream["truncated"] = False
    if postponed:
        state["paged_metadata"] = True
    # Protect the outer MCP envelope too. Keep a useful text fallback for
    # clients that don't expose structuredContent.
    while work and remaining and limit:
        for key in list(work):
            check()
            stream, pos = streams[key], positions[key]
            event, version = work[key].popleft()
            eid = event["id"]
            text = event["content"]
            partial = pos.get("fragment", {})
            offset = partial.get("offset", 0) if partial.get("version") == version else 0
            part = partial.get("part", 0) if offset else 0
            count = min(remaining, len(text) - offset)
            while True:
                end = offset + count
                row = dict(event, content=text[offset:end], part=part, offset=offset, more=end < len(text))
                cost = len(encode(row).encode()) + 4
                if used + cost <= MAX_PAGE - 4096:
                    break
                count //= 2
                if not count:
                    remaining = 0
                    break
            if not remaining:
                break
            stream["events"].append(row)
            used += cost
            remaining -= count
            limit -= 1
            if end < len(text):
                pos["fragment"] = dict(id=eid, version=version, offset=end, part=part + 1)
                remaining = 0
            else:
                if partial.get("version") == version:
                    pos.pop("fragment")
                pos["seen"][eid] = version
                stream["truncated"] = bool(work[key])
                if not stream["truncated"]:
                    work.pop(key, None)
            if not remaining or not limit:
                break
    waiting = (
        postponed + [k for k in work if not streams[k]["events"]] + [k for k in work if streams[k]["events"]]
    )
    state["order"] = waiting + [k for k in order if k not in waiting]
    page["has_more"] = bool(waiting)
    if args["range"] == "full":
        for stream in page["sessions"]:
            if not stream["truncated"]:
                stream["next_cursor"] = None
        if not waiting and not source_errors:
            page["next_cursor"] = None
    if page["next_cursor"]:
        save(token, state)
    return page
