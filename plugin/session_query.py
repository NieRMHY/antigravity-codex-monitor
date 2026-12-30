"""One read-only service for the host, the Codex peer and the DSH worker."""

from collections import defaultdict
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from codex_paths import codex_home, dsh_home
import dsh_options
import routing
import run_models
import session_events as events
import session_cursor as cursors
from session_cursor import Refused, digest, encode

ACTIVE = {"pending", "running", "waiting", "queued", "starting", "waiting_input", "waiting_approval"}
DEFAULTS = dict(
    active_only=True,
    conversation_id="",
    session_ids=[],
    project="",
    executor="",
    exclude_self=False,
    exclude_parent=False,
    exclude_conversation_ids=[],
    exclude_session_ids=[],
    range="incremental",
    since="",
    until="",
    detail="summary",
    include_subagents=False,
    include_thinking=False,
    cursor="",
    seq=None,
    limit=100,
    max_chars=32000,
)
CHOICES = {
    "executor": ("", "antigravity", "codex", "dsh"),
    "range": ("incremental", "full"),
    "detail": ("messages", "summary", "full"),
}
SLOTS = threading.BoundedSemaphore(8)


def options(fields):
    if not isinstance(fields, dict) or fields.keys() - DEFAULTS.keys() or len(encode(fields).encode()) > 64000:
        raise Refused("invalid_arguments")
    args = {**DEFAULTS, **fields}
    for k, v in args.items():
        if k == "seq":
            if v is not None and (type(v) != int or v < 0 or args["cursor"] or args["range"] != "incremental"):
                raise Refused("invalid_arguments")
        elif type(v) != type(DEFAULTS[k]) or (k in CHOICES and v not in CHOICES[k]):
            raise Refused("invalid_arguments")
        if isinstance(v, list) and (len(v) > 256 or not all(map(routing.is_identity, v))):
            raise Refused("invalid_arguments")
        if isinstance(v, str) and len(v) > 2048:
            raise Refused("invalid_arguments")
    if args["conversation_id"] and not routing.is_identity(args["conversation_id"]):
        raise Refused("invalid_arguments")
    if not 1 <= args["limit"] <= 500 or not 1 <= args["max_chars"] <= 120000:
        raise Refused("invalid_arguments")
    if args["project"] and not Path(args["project"]).is_absolute():
        raise Refused("invalid_arguments")
    for field in ("since", "until"):
        args[field] = events.stamp(args[field]) if args[field] else None
    if None not in (args["since"], args["until"]) and args["since"] >= args["until"]:
        raise Refused("invalid_arguments")
    return args


def registered():
    """No schema migration, recovery, polling, notification or acknowledgement."""
    with routing.connection(timeout=0.4) as db:
        if db is None:
            return []
        result = [
            dict(row)
            for row in db.execute("""
            SELECT id,attempt_id,conversation,executor,status,started,updated,cwd,workspace_source,workspace_checkout,
                   CASE WHEN executor='codex' AND native_turn_id IS NULL THEN prompt END AS match_prompt,
                   native_session_id,native_turn_id,resume,parent_dispatch_id,cancel_requested,
                   json_extract(trace,'$.session_id') AS recorded,
                   json_extract(trace,'$.workdir') AS workdir,
                   json_extract(trace,'$.handoff_from') AS handoff,
                   json_extract(trace,'$.dsh_request') AS request,
                   json_extract(trace,'$.dsh_user_seq') AS user_seq,
                   json_extract(trace,'$.batch_launch') AS launch,
                   json_extract(trace,'$.model') AS model
            FROM jobs WHERE executor IN ('dsh','codex') ORDER BY started DESC,rowid DESC""")
        ]
    ends = {}
    for job in result:
        sid = job["native_session_id"] or job["recorded"]
        job["sid"] = sid if routing.is_identity(sid) and sid != job["handoff"] else ""
        key = (job["executor"], job["sid"])
        job["until"] = min(
            ends.get(key, 2**63 - 1), job["updated"] + 1 if job["status"] not in ACTIVE else 2**63 - 1
        )
        if job["started"]:
            ends[key] = job["started"]
    return result


def caller(jobs, dispatch, attempt, sid):
    job = next((j for j in jobs if j["id"] == dispatch), None)
    if (
        not job
        or not attempt
        or job["attempt_id"] != attempt
        or job["status"] != "running"
        or job["cancel_requested"]
        or not job["sid"]
        or (sid and job["sid"] != sid)
    ):
        raise Refused("inactive_source")
    return job


def lineage(jobs, ids):
    graph = defaultdict(set)
    for j in jobs:
        node = ("dispatch", j["id"])
        links = [("dispatch", j["parent_dispatch_id"])]
        links.extend((j["executor"], j[k]) for k in ("sid", "handoff", "resume", "recorded"))
        for link in links:
            if link[1]:
                graph[node].add(link)
                graph[link].add(node)
    found = set(ids)
    stack = list(found)
    while stack:
        if len(found) > 8192:
            raise Refused("lineage_limit")
        for key in graph[stack.pop()]:
            if key not in found:
                stack.append(key)
                found.add(key)
    return found


def directory(value):
    return os.path.normcase(os.path.normpath(value)) if value and Path(value).is_absolute() else ""


def host_catalog(owner, jobs, broad):
    chats = {owner: "running"}
    chats.update({j["conversation"]: "running" for j in jobs if j["status"] in ACTIVE})
    if broad:
        for j in jobs:
            chats.setdefault(j["conversation"], "unknown")
    for root in run_models.brain_roots():
        dbpath = root.parent / "conversation_summaries.db"
        if dbpath.is_file():
            try:
                with closing(sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
                    columns = {r[1] for r in db.execute("PRAGMA table_info(conversation_summaries)")}
                    sql = "SELECT conversation_id,status FROM conversation_summaries"
                    if "parent_conversation_id" in columns:
                        sql += " WHERE coalesce(parent_conversation_id,'')=''"
                    for cid, status in db.execute(sql):
                        if routing.is_identity(cid) and (broad or cid == owner):
                            chats.setdefault(
                                cid,
                                "running"
                                if status in ("CASCADE_RUN_STATUS_RUNNING", "running")
                                else "idle"
                                if status == "CASCADE_RUN_STATUS_IDLE"
                                else "unknown",
                            )
            except sqlite3.Error:
                pass
    return chats


def native_files(source, wanted, discover, check):
    """Only descend through trusted provider trees, never a model-supplied path."""
    if not wanted and not discover:
        return
    if source == "codex":
        roots = [codex_home() / k for k in ("sessions", "archived_sessions")]
        pattern = "rollout-*.jsonl*"
    else:
        roots = [dsh_home() / "sessions"]
        pattern = "*/session-*/session.v*.jsonl*"
    for root in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        for path in root.rglob(pattern) if source == "codex" else root.glob(pattern):
            check()
            if source == "codex":
                match = re.search(
                    r"(" + routing.session_routes.UUID.pattern + r")\.jsonl(?:\.zst|\.zstd)?$", path.name, re.I
                )
                if not match:
                    continue
                sid = match[1]
            else:
                sid = path.parent.name
                if not re.fullmatch(
                    r"session\.v[0-9]+\.jsonl(?:\.zstd|\.zst)?", path.name
                ) or not routing.is_identity(sid):
                    continue
            if not discover and sid not in wanted:
                continue
            try:
                first = next(events.records(path, root, check, header=True), {})
                if source == "codex":
                    meta = first.get("payload", {})
                    if (
                        first.get("type") != "session_meta"
                        or (meta.get("id") or meta.get("session_id")) != sid
                    ):
                        continue
                else:
                    meta = first if first.get("type") == "session" else {}
                    if meta.get("id") != sid:
                        continue
                yield sid, meta, path, root
            except Refused:
                raise
            except events.READ_ERRORS:
                continue


def selection(args, rule, owner, jobs, self_chain, state, check, warnings):
    broad = rule["scope"] in ("all", "project")
    scope = directory(rule["project"])
    project = directory(args["project"])
    filters = set(args["session_ids"])
    excluded = set(args["exclude_session_ids"])
    excluded_chats = set(args["exclude_conversation_ids"])
    selected = args["executor"]
    denied = lineage(jobs, [(kind, i) for i in excluded for kind in ("dispatch", "dsh", "codex")])
    if args["exclude_self"]:
        denied.update(self_chain)
    streams = {}
    roots = defaultdict(list)
    for j in jobs:
        roots[(j["executor"], j["sid"] or "@" + j["id"])].append(j)

    def matches(folder, values):
        return not folder or any(directory(p) == folder for p in values)

    def permits(chat, paths):
        if chat in excluded_chats or (args["conversation_id"] and chat != args["conversation_id"]):
            return False
        if not broad and chat != owner:
            return False
        return matches(scope, paths) and matches(project, paths)

    def add(source, sid, chat, status, group, **internal):
        if selected and selected != source or (source, sid) in denied or sid in excluded:
            return
        ids = [j["id"] for j in group]
        if filters and not filters.intersection([sid, *ids]) and not internal.get("_child"):
            return
        key = digest([source, sid or "@" + ids[0]])
        # Replace pre-launch placeholders, including a single-stream cursor.
        for j in group:
            alias = digest([source, "@" + j["id"]])
            if sid and alias in state["streams"] and alias != key:
                prior = state["streams"].pop(alias)
                if args["range"] == "full":
                    prior["end"] = {}
                state["streams"].setdefault(key, prior)
                state["order"] = [key if k == alias else k for k in state["order"] if k != key]
                if state["focus"] == alias:
                    state["focus"] = key
        if state["focus"] and key != state["focus"] and not args["include_subagents"]:
            return
        if args["cursor"] and args["range"] == "full" and key not in state["streams"]:
            return
        if args["active_only"] and status not in ACTIVE and key not in state["streams"]:
            if status == "unknown":
                warnings.add("activity_unknown")
            return
        streams[key] = dict(
            executor=source,
            session_id=sid or None,
            conversation_id=chat or None,
            dispatch_id=ids[0] if ids else None,
            dispatch_ids=ids,
            status=status,
            model=None,
            turns=[
                dict(
                    dispatch_id=j["id"],
                    conversation_id=j["conversation"],
                    turn_id=j["native_turn_id"],
                    status=j["status"],
                )
                for j in group
            ],
            error=None,
            _group=group,
            **internal,
        )

    if selected in ("", "antigravity"):
        for cid, status in host_catalog(owner, jobs, broad).items():
            if cid == owner and (
                (args["exclude_parent"] and self_chain) or (args["exclude_self"] and not self_chain)
            ):
                continue
            paths = dsh_options.bound_folders(cid) if project or scope else []
            if not permits(cid, paths):
                continue
            paths = run_models.transcript_paths(cid)
            path = next((p for p in paths if p.is_file()), None)
            if path or cid == owner:
                add("antigravity", cid, cid, status, [], _file=(path, path.parents[3]) if path else None)

    for (source, identity), group in roots.items():
        admitted = [
            j
            for j in group
            if permits(
                j["conversation"], [j[k] for k in ("cwd", "workdir", "workspace_source", "workspace_checkout")]
            )
            and ("dispatch", j["id"]) not in denied
        ]
        if filters and identity not in filters:
            admitted = [j for j in admitted if j["id"] in filters]
        if not admitted:
            continue
        job = admitted[0]
        status = (
            job["launch"]
            if job["launch"] in ("queued", "starting") and job["status"] == "running"
            else job["status"]
        )
        add(source, job["sid"], job["conversation"], status, admitted)

    native = {}
    for source in ("codex", "dsh"):
        if selected and selected != source:
            continue
        wanted = {s["session_id"] for s in streams.values() if s["executor"] == source and s["session_id"]}
        discover = (broad and not args["conversation_id"]) or (args["include_subagents"] and bool(wanted))
        for sid, meta, path, root in native_files(source, wanted, discover, check):
            key = digest([source, sid])
            if key in native:
                old = native[key][1]
                if path.parent != old.parent or path.name.split(".jsonl")[0] != old.name.split(".jsonl")[0]:
                    native[key] = ({}, old, None)
                elif path.suffix == ".jsonl":
                    native[key] = (meta, path, root)
                continue
            native[key] = (meta, path, root)
        for key, (meta, path, root) in native.items():
            if not root or not meta:
                continue
            sid = meta.get("id") or meta.get("session_id")
            if key != digest([source, sid]):
                continue
            if (
                meta.get("parent_thread_id")
                or meta.get("parentSession")
                or meta.get("isSeeded")
                or meta.get("origin") in ("side", "subagent", "rewind")
                or isinstance(meta.get("source"), dict)
                and "subagent" in meta["source"]
            ):
                streams.pop(key, None)
                continue
            if (source, sid) not in roots and broad and permits("", [meta.get("cwd")]):
                add(source, sid, "", "unknown", [])

    live = {}
    dsh_ids = [
        s["session_id"]
        for s in streams.values()
        if s["executor"] == "dsh"
        and s["session_id"]
        and (
            s["status"] in ACTIVE
            or digest(["dsh", s["session_id"]]) not in native
            or args["include_subagents"]
        )
    ]
    discover = broad and not args["conversation_id"] and selected in ("", "dsh")
    if dsh_ids or discover:
        try:
            live = events.live(dsh_ids, check, args["include_subagents"], discover,
                               summaries=args["include_thinking"])
        except Refused:
            raise
        except events.READ_ERRORS:
            warnings.add("dsh_sdk_unavailable")
        if live.get("errors"):
            warnings.add("dsh_incomplete")
        for meta in live.get("headers", []):
            sid = meta.get("session_id")
            if (
                discover
                and routing.is_identity(sid)
                and ("dsh", sid) not in roots
                and permits("", [meta.get("cwd")])
            ):
                add("dsh", sid, "", "running" if meta.get("live") else "unknown", [])
    if not selected and filters:
        for value in filters:
            if (
                len(
                    {s["executor"] for s in streams.values() if value in [s["session_id"], *s["dispatch_ids"]]}
                )
                > 1
            ):
                raise Refused("ambiguous_session")
    if args["seq"] is not None and (
        len(streams) != 1 or args["include_subagents"] or next(iter(streams.values()))["executor"] != "dsh"
    ):
        raise Refused("ambiguous_seq")
    pending = list(streams)
    for key in pending:
        check()
        s = streams[key]
        group = s.pop("_group")
        sid = s["session_id"]
        source = s["executor"]
        child = s.pop("_child", None)
        file = s.pop("_file", None)
        if not sid:
            continue
        if key in native:
            meta, path, root = native[key]
            if not root:
                s["error"] = "ambiguous_session"
                continue
            file = (path, root)
        if group and isinstance(group[0]["model"], str):
            s["model"] = events.clean(group[0]["model"])[:128]
        try:
            bundle = live.get("streams", {}).get(sid) if source == "dsh" else None
            if bundle:
                rows = bundle["events"]
            elif file:
                # A DSH writer may still hold a partial zstd frame. Never
                # consume a hot fallback file without a stable observation.
                if (
                    source == "dsh"
                    and s["status"] in ACTIVE
                    and time.time() - file[0].stat().st_mtime < 0.25
                    and live
                ):
                    s["error"] = "source_unavailable"
                    continue
                rows = list(events.records(*file, check))
                if source == "codex":
                    header = rows[0].get("payload") or {}
                    if (header.get("id") or header.get("session_id")) != sid:
                        raise ValueError("changed Codex header")
                if source == "dsh" and (
                    not rows or rows[0].get("type") != "session" or rows[0].get("id") != sid
                ):
                    raise ValueError("changed DSH header")
                if source == "dsh" and s["status"] in ACTIVE:
                    warnings.add("dsh_persisted_only")
            else:
                s["error"] = "source_unavailable"
                continue
            if source == "dsh" and child and not bundle and rows[0].get("inheritedEventCount"):
                raise ValueError("inherited child history")
            if child and source == "codex":
                rows = events.child_turns(rows, child[1])
            if args["seq"] is not None and not any(type(r.get("seq")) == int for r in rows):
                raise Refused("ambiguous_seq")
            # A project or explicit chat filter must not expose other turns
            # of a shared native session. Child edges are attested in-scope.
            all_turns = bool(
                child
                or not group
                or (
                    rule["scope"] == "all"
                    and not args["conversation_id"]
                    and not excluded_chats
                    and not project
                    and not filters.intersection(s["dispatch_ids"])
                )
            )
            links = []
            if source == "codex" and not all_turns:
                events.match_exec(rows, group)
                for turn, j in zip(s["turns"], group):
                    turn["turn_id"] = j["native_turn_id"]
            result, model, error = events.visible(rows, source, sid, group, args, all_turns, check, links)
            s.update(_events=result, model=model or s["model"], error=error)
            if child:
                s["parent_session_id"] = child[0]
            if args["include_subagents"] and not error:
                for branch, created in links:
                    branch_key = digest([source, branch])
                    if branch_key in streams or (source, branch) in roots or not routing.is_identity(branch):
                        continue
                    entry = native.get(branch_key)
                    h = entry[0] if entry else live.get("streams", {}).get(branch, {}).get("header", {})
                    if source == "dsh":
                        if (
                            h.get("origin") != "subagent"
                            or h.get("parentSession") != sid
                            or (
                                entry
                                and key in native
                                and directory(h.get("cwd")) != directory(native[key][0].get("cwd"))
                            )
                            or not created
                            or h.get("createdAt") != created
                            or h.get("isSeeded")
                        ):
                            continue
                    else:
                        spawn = ((h.get("source") or {}).get("subagent") or {}).get("thread_spawn") or {}
                        if (
                            h.get("parent_thread_id") != sid
                            or spawn.get("parent_thread_id") != sid
                            or directory(h.get("cwd")) != directory(native[key][0].get("cwd"))
                        ):
                            continue
                    add(source, branch, s["conversation_id"], s["status"], group, _child=(sid, created))
                    if branch_key in streams:
                        pending.append(branch_key)
        except Refused:
            raise
        except events.READ_ERRORS:
            s["error"] = "source_unavailable"
    if state["focus"]:
        streams = {k: v for k, v in streams.items() if k == state["focus"]}
    return streams


def enabled():
    import tool_loading

    root = Path(__file__).resolve().parent
    raw = tool_loading.read(root)
    if raw is None:
        return True
    _, entry = tool_loading.connection(tool_loading.parse(raw))
    return "read_session" not in tool_loading.summary(entry)["disabled"]


def read(fields, *, owner="", dispatch="", attempt="", sid="", proof="", cancelled=lambda: False):
    """owner is internal. Public callers must supply a one-use hook proof or a bound worker."""

    def fail(code):
        return dict(
            error=code,
            sessions=[],
            partial=True,
            warnings=[code],
            has_more=False,
            next_cursor=args.get("cursor") if code in ("busy", "cancelled", "timeout") else None,
        )

    args = {}
    try:
        args = options(fields)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return fail("invalid_arguments")
    if not SLOTS.acquire(False):
        return fail("busy")
    deadline = time.monotonic() + 7

    def check():
        if cancelled():
            raise Refused("cancelled")
        if time.monotonic() > deadline:
            raise Refused("timeout")

    try:
        if not enabled():
            raise Refused("disabled")
        if not dispatch and not owner:
            owner = cursors.verify(proof, args)
        target = "worker" if dispatch else "host"
        rule = cursors.settings()[target]
        if (
            rule["scope"] == "off"
            or args["detail"] == "full"
            and not rule["full"]
            or args["include_subagents"]
            and not rule["children"]
        ):
            raise Refused("permission_denied")
        jobs = registered()
        chain = set()
        if dispatch:
            job = caller(jobs, dispatch, attempt, sid)
            owner = job["conversation"]
            chain = lineage(jobs, [("dispatch", dispatch)])
        identities = (
            [digest(["dispatch", dispatch])] + [digest(k) for k in chain]
            if dispatch
            else [digest(["host", owner])]
        )
        state = cursors.resume(args, identities, rule["revision"])
        warnings = set()
        streams = selection(args, rule, owner, jobs, chain, state, check, warnings)
        check()
        if args["include_thinking"]:
            for stream in streams.values():
                available = any(e["type"] == "thinking_summary" for e in stream.get("_events", ()))
                stream["thinking_summary"] = ("unavailable" if stream.get("error") else
                                              "available" if available else "unsupported")
            if not streams or all(s["thinking_summary"] == "unsupported" for s in streams.values()):
                warnings.add("thinking_unsupported")
        page = cursors.paginate(streams, state, args, warnings, check)
        if cursors.settings()[target] != rule or not enabled():
            raise Refused("permission_changed")
        if dispatch:
            current = caller(registered(), dispatch, attempt, sid)
            if (current["conversation"], current["sid"]) != (owner, job["sid"]):
                raise Refused("inactive_source")
        check()
        return page
    except Refused as e:
        return fail(str(e))
    except sqlite3.OperationalError:
        return fail("busy")
    except events.READ_ERRORS + (sqlite3.Error,):
        return fail("source_unavailable")
    finally:
        SLOTS.release()


def text(page):
    raw = encode(page)
    if len(raw.encode()) <= 48000:
        return raw
    # Keep a complete usable checkpoint even for a text-only MCP consumer.
    return encode(
        {
            **page,
            "sessions": [
                {k: s[k] for k in ("executor", "session_id", "status", "error", "truncated", "next_cursor")}
                for s in page["sessions"][:50]
            ],
            "text_summary": True,
            "hint": "For event text retry the original cursor with a smaller limit and max_chars.",
        }
    )
