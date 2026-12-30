"""One ordered directory for the history menu, chat cards and pinned detail."""
from collections import Counter, OrderedDict
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from threading import Lock
import time
from typing import NamedTuple

import routing
import run_models
from monitor_language import active_language


def row_key(row):
    return row.get("executor") or "codex", row.get("conversation_id") or "", row["session_id"]


def native_rows(sessions, format_time):
    """Join registered Codex rounds even before their rollout becomes readable.

    In all-history mode split multi-owner rollouts on the owning turn. A
    dispatch-less local turn must not be attached to a different chat's row.
    """
    groups = {}
    output = []
    for row in sessions:
        if row.get("executor") == "dsh":
            output.append(row)
            continue
        for turn in row["turns"]:
            owner = turn.get("conversation_id") or ""
            sid = turn.get("native_session_id") or row["session_id"]
            groups.setdefault((owner, sid), []).append((row, turn))
    for (owner, sid), records in groups.items():
        row = records[-1][0]
        if len(records) == len(row["turns"]) and all(source is row for source, _ in records):
            row["session_id"] = sid
            output.append(row)
            continue
        records.sort(key=lambda pair: pair[1].get("started_ms") or 0)
        row, last = records[-1]
        turns = [t for _, t in records]
        updated = max(max(t.get("last_event_ms") or 0,
                          (t.get("started_ms") or 0) + (t.get("duration_s") or 0)*1000) for t in turns)
        merged = dict(row, session_id=sid, turns=turns, conversation_id=owner, status=last["status"],
                      dispatch_ids=[t["dispatch_id"] for t in turns if t.get("dispatch_id")],
                      updated_ms=updated, updated_fmt=format_time(updated), tokens_used=0)
        for t in turns:
            if (t.get("tokens") or {}).get("scope") == "session":
                t["tokens"] = None
        output.append(merged)
    return output


def order(row):
    # Rank a merged task once, before summaries discard earlier rounds.
    # A queue start, continuation or native wake-up changes only its activity.
    stamp = row.get("task_created_ms")
    if stamp is None:
        stamps = (t.get("dispatch_created_ms", t.get("started_ms")) for t in row["turns"]
                  if t.get("dispatch_id") or t.get("conversation_id"))
        stamp = min((s for s in stamps if s is not None), default=None)
    if stamp is None:
        # Unbound local history still follows native activity.
        stamp = row.get("updated_ms") or 0
        for turn in row["turns"]:
            stamp = max(stamp, turn.get("last_event_ms") or 0,
                        (turn.get("started_ms") or 0) + (turn.get("duration_s") or 0)*1000)
    # Unbound legacy launches may still be waiting for their first rollout.
    # Keep them visible in bounded history alongside other live local sessions.
    local_live = not row.get("conversation_id") and row["status"] == "running"
    return not local_live, -stamp, row_key(row)


def summary(row, *, minimal=False):
    """Keep row identities and live controls. Load text and logs on selection."""
    first, last = row["turns"][0], row["turns"][-1]
    fields = ("turn_id", "dispatch_id", "conversation_id", "executor", "started_ms", "started_fmt",
              "duration_s", "status", "last_event_ms", "model", "model_display", "effort", "model_inherited",
              "workspace_kind", "receipt_policy", "session_owner", "owner_revision", "cmd_count",
              "dsh_external_running", "dsh_external_started_ms", "awaiting_user", "native_session_id",
              "worker_running", "cancel_token", "dsh_schedule_token", "stop_state", "activity_preview", "launch_state")
    turn = {k: last[k] for k in fields if k in last}
    turn.update(prompt=(last.get("prompt") or "")[:180], final_message=(last.get("final_message") or "")[:180],
                events=[], files=[])
    rank = order(row)
    data = dict(row, _order=rank, task_created_ms=-rank[1], turns=[turn], history_preview=True, turn_count=row.get("turn_count", len(row["turns"])),
                first_started_ms=row.get("first_started_ms", first.get("started_ms")),
                first_prompt=row.get("first_prompt") or (first.get("prompt") or "")[:180])
    if minimal:
        for field in ("project_key", "project_root", "dsh_workspace"):
            data.pop(field, None)
        for field in ("project", "model", "display_title"):
            if field in data:
                data[field] = data[field][:100]
        data["cwd"] = ""
        data["dispatch_ids"] = data.get("dispatch_ids", [])[-1:]
    return data


_lock = Lock()
_catalogs = OrderedDict()
_orders = OrderedDict()
_live_rows = OrderedDict()


def _remember(cache, key, value, limit):
    with _lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)


def _slice(keys, page, size):
    page = min(max(page, 0), max(0, (len(keys)-1)//size))
    start = page*size
    return page, keys[start:start+size], start+size < len(keys)


def _digest(data):
    return hashlib.blake2s(json.dumps(data, separators=(",", ":")).encode(), digest_size=16).hexdigest()


class GlobalSources(NamedTuple):
    fixed: list
    native: dict
    quota: dict | None
    pending: bool
    progress: dict | None = None


def source_stamp(files, titles, changes=None):
    """Separate DSH job updates from changes that require a fresh ownership merge."""
    if isinstance(files, GlobalSources):
        bindings = [(sid, t["source"], t["rollout_path"]) for sid, (t, _) in files.native.items()]
        base = _digest([titles, files.fixed, bindings])
        native = {sid: _digest(record) for sid, record in files.native.items()}
        catalog = _digest([base, native, files.progress])
        if changes is not None:
            changes.update(base=catalog if files.pending else base, native=native,
                           catalog=catalog, quota=files.quota)
            if files.progress and not files.pending:
                # Ignore only the DB file and WAL stamps. Retain transcript,
                # ownership, history, delivery and interaction revisions.
                changes.update(progress=files.progress, progress_base=_digest(
                    [titles, files.fixed[0][3:], files.fixed[1:], native]))
            changes["local_exec"] = {sid:t for sid, (t, _) in files.native.items()
                                     if t["source"] == "exec"}
        return _digest([catalog, files.quota])
    if changes is not None and isinstance(files, tuple) and len(files) == 7:
        minute, jobs, launches, related, external, paths, quota = files
        # Reuse only stable bindings. Native projection revisions belong to
        # the affected DSH session. Adding/removing a binding or issue is global.
        native = {}
        if isinstance(external, list) and all(isinstance(x,(list,tuple)) and len(x)==3 for x in external):
            native = {sid:rev for sid,rev,_ in external}
            external = [(sid,issue) for sid,_,issue in external]
        fixed, updates = [], {}
        sessions = {row[8] for row in jobs if row[1] == "dsh" and row[2] != "pending" and len(row)>8}
        logs, other_paths = {}, []
        for path, stamp in paths:
            log = Path(path)
            if log.parent.name in sessions and log.name.startswith("session.v"):
                logs.setdefault(log.parent.name, []).append((path, stamp))
            else:
                other_paths.append((path, stamp))
        for row in jobs:
            if row[1] == "dsh" and row[2] != "pending":
                fixed.append((*row[:3], *row[4:13]))
                sid = row[8] if len(row)>8 else None
                updates[row[0]] = (row[3], *row[13:], native.get(sid), tuple(logs.get(sid, ())))
            else:
                fixed.append(row)
        changes.update(base=_digest([titles, minute, fixed, launches, related, external, other_paths]), updates=updates,
                       catalog=_digest([files[:-1], titles]), quota=quota)
    return _digest([files, titles])


def _refresh(build, detail, prior, changes, conversation):
    _, directory, _, versions = prior
    field = "native" if "native" in changes else "updates"
    if field == "native" and changes.get("progress") != versions.get("progress"):
        if not changes.get("progress_base") or changes["progress_base"] != versions.get("progress_base"):
            return None
        field = "progress"
    changed = [key for key, stamp in changes[field].items() if versions[field].get(key) != stamp]
    if not 0 < len(changed) <= 8:
        return None
    # Resolve changed rows and all their siblings with the same scoped merge as
    # the initial scan. Never re-use a snapshot after a rebind or a deletion.
    if field == "native":
        # Read all owners and rounds of the changed session, never just the
        # currently displayed owner. New / missing groups require a full merge.
        if len(changed) != 1 or not routing.is_identity(changed[0]):
            return None
        sid = changed[0]
        data = detail(sid, "", "codex", conversation, catalog=True)
        expected = {k for k in directory if k[0] == "codex" and k[2] == sid}
        if {row_key(row) for row in data["sessions"]} != expected:
            return None
    else:
        data = build(-1, "", "", conversation, "", selection=([], changed, [], 0), catalog=True)
    updates = {row_key(row): row for row in data.pop("sessions")}
    if not updates or any(k not in directory or row.get("display_owner") != directory[k].get("display_owner")
                          or row.get("dispatch_ids") != directory[k].get("dispatch_ids") for k, row in updates.items()):
        return None
    merged = directory.copy()
    for k, row in updates.items():
        merged[k] = summary(row)
    ordered = dict(sorted(merged.items(), key=lambda item: item[1]["_order"]))
    return data, ordered, list(ordered), changes


def _database_stamp():
    db = routing.database()
    return run_models.signature(db), routing.panel_wal_signature(db)


def read(build, detail, *, stamp, conversation, deck, query, page, limit, sid="", did="",
         deck_page=0, list_revision="", anchor="", focus_executor="", focus_owner="", force=False, changes=None):
    """Keep ordered summaries separate from versioned, conversation-scoped live rows."""
    individual = os.environ.get("ANTIGRAVITY_MONITOR_FULL_LIVE_ROWS") == "1"
    if individual:
        changes = None
    query = query.strip().casefold()[:240]
    scope = (str(routing.database()), active_language(), conversation, query)
    start = _database_stamp()
    # Quota updates must reach the panel but do not invalidate task summaries.
    key = (scope, changes["catalog"] if changes and stamp else stamp)
    with _lock:
        cached = None if force else _catalogs.get(key)
    if cached is None and not query and changes and not force:
        with _lock:
            prior = next((v for (s, _), v in reversed(_catalogs.items())
                          if s == scope and v[3] and (v[3]["base"] == changes["base"] or
                              (changes.get("progress_base") and
                               changes["progress_base"] == v[3].get("progress_base")))), None)
        if prior:
            cached = _refresh(build, detail, prior, changes, conversation)
            if cached:
                _remember(_catalogs, key, cached, 4)
    if cached is None:
        source = build(-1, "", "", conversation, query, catalog=True)
        directory, hits = {}, []
        for row in source.pop("sessions"):
            k = row_key(row)
            if k in directory:
                continue
            if row.pop("_match", True):
                hits.append(k)
            directory[k] = summary(row)
        cached = (source, directory, hits, changes)
        if stamp and len(directory) <= 5000:
            _remember(_catalogs, key, cached, 4)
    source, directory, hits, versions = cached
    state = deepcopy(source)
    if changes and versions is not changes:
        state["codex_quota"] = changes["quota"]
    state["server_time_ms"] = routing.now_ms()
    if deck is None:
        deck = next((k[1] for k in directory if k[1]), "")
    if conversation:
        deck = conversation
    state["deck_conversation"] = deck
    cards = [k for k, row in directory.items() if deck and k[1] == deck and row.get("display_owner", k[1]) == deck]
    shared = bool(conversation and not query)
    history = cards if shared else hits
    if conversation and query:
        owned = set(cards)
        history = [k for k in hits if k in owned]
    deck_size = limit if shared else 50
    identity = (*scope, deck, limit)
    version = _digest([identity, history, cards])
    latest = version
    current_cards, current_history = cards, history
    now = time.monotonic()
    if list_revision and (page or deck_page) and version != list_revision:
        with _lock:
            previous = _orders.get((identity, list_revision))
        # Never retain removed, transferred or no-longer-matching rows.
        if (previous and now - previous[0] < 300 and set(previous[1]).issubset(history)
                and set(previous[2]).issubset(cards)):
            _, history, cards = previous
            version = list_revision
        elif anchor:
            page = next((i//limit for i, k in enumerate(history)
                         if json.dumps(k, separators=(",", ":"), ensure_ascii=False) == anchor), page)
        state["list_updated"] = True
    if len(history) + len(cards) <= 20000:
        _remember(_orders, (identity, latest), (now, current_history, current_cards), 24)
    page, rows, more = _slice(history, page, limit)
    deck_page, shown, deck_more = _slice(cards, page if shared else deck_page, deck_size)
    state.update(supports_task_paging=True, list_revision=version, history_page=page, history_total=len(history),
                 history_keys=rows, history_more=more, history_session_ids=[k[2] for k in rows],
                 deck_page=deck_page, deck_more=deck_more, deck_total=len(cards), deck_keys=shown,
                 deck_status_counts=dict(Counter(directory[k]["status"] for k in cards)))
    keys = dict.fromkeys([*rows, *shown])
    shown_set = set(shown)
    running = [(i, k) for i, k in enumerate(current_cards)
               if k not in shown_set and directory[k]["status"] == "running"]
    if running:
        i, target = running[0]
        state["running_target"] = dict(key=target, page=i//deck_size, count=len(running))
    positions = {k:i//deck_size for i,k in enumerate(current_cards)}
    questions = {}
    if state["pending_questions"]:
        dispatched = {job:k for k, row in directory.items() for job in row.get("dispatch_ids", ())}
    for notice in state["pending_questions"]:
        k = dispatched.get(notice["dispatch_id"], row_key(notice))
        notice["session_id"] = k[2]
        questions[k] = notice["dispatch_id"]
        position = positions.get(k)
        if position is not None:
            notice["deck_page"] = position

    def matches(k):
        if conversation and k not in positions:
            return False
        if did:
            return did in directory[k].get("dispatch_ids", ()) or k[2] == did
        return sid and (sid == k[2] or sid in directory[k].get("dispatch_ids", ())) and (
            not focus_executor or (k[0], k[1]) == (focus_executor, focus_owner))

    selected = next((k for k in directory if matches(k)), None) if sid or did else None
    selected = selected or next(iter(keys), None)
    if selected:
        state["selected_key"] = selected
        keys[selected] = None
        if selected in cards:
            state["selected_page"] = cards.index(selected)//deck_size
        if selected in history:
            state["selected_history_page"] = history.index(selected)//limit
    state["sessions"] = [deepcopy(directory[k]) for k in keys]
    for row in state["sessions"]:
        row.pop("_order", None)
    missing = False
    requests = {}
    fresh = []
    for at, k in enumerate(keys):
        if k != selected and k not in questions and directory[k].get("status") != "running":
            continue
        dispatches = directory[k].get("dispatch_ids") or []
        dispatch = did if did in dispatches else questions.get(k, dispatches[-1] if dispatches else "")
        if not routing.is_identity(k[2]) or (dispatch and not routing.is_identity(dispatch)):
            continue
        # A pinned detail or an open question always gets fresh action tokens.
        # Reuse a sibling only while the entire native binding and all attempts agree.
        cache_key = None
        if (conversation and not query and changes and "updates" in changes and not force and k[0] == "dsh"
                and k != selected and k not in questions and dispatches
                and all(d in changes["updates"] for d in dispatches)):
            versions = tuple((d, changes["updates"][d]) for d in dispatches)
            cache_key = (scope, changes["base"], k, versions)
            with _lock:
                hit = _live_rows.get(cache_key)
            if hit:
                state["sessions"][at] = deepcopy(hit)
                continue
        requests[k] = (at, dispatch, cache_key)
    # The scoped merge resolves all siblings in one read. Codex retains its
    # per-rollout hydration path, as do sessions without an explicit dispatch.
    group = {dispatch for k, (_, dispatch, _) in requests.items() if k[0] == "dsh" and dispatch}
    combined = {}
    if not individual and len(group) > 1:
        hydrated = build(-1, "", "", conversation, "", selection=([], group, [], 0), detail=True)
        combined = {row_key(s): s for s in hydrated["sessions"]}
    if not individual and not conversation and changes and changes.get("local_exec"):
        # Hydrate unbound exec rows together, using only the files that passed
        # discovery. Owned rows still resolve their complete launch history.
        local = [changes["local_exec"][k[2]] for k in requests
                 if k[:2] == ("codex", "") and not directory[k].get("dispatch_ids")
                 and k[2] in changes["local_exec"]]
        if len(local) > 1:
            hydrated = build(-1, "", "", "", "", selection=(local, [], [], 0), detail=True)
            combined.update((row_key(s), s) for s in hydrated["sessions"] if not s.get("dispatch_ids"))
    for k, (at, dispatch, cache_key) in requests.items():
        full = combined.get(k)
        if not full or (dispatch and dispatch not in full.get("dispatch_ids", ())):
            hydrated = detail(k[2], dispatch, k[0], conversation)
            full = next((s for s in hydrated["sessions"] if row_key(s) == k), None)
        if full:
            state["sessions"][at] = full
            if (cache_key and full.get("dispatch_ids") == directory[k].get("dispatch_ids")
                    and len(json.dumps(full, ensure_ascii=False)) <= 96_000):
                fresh.append((cache_key, full))
        else:
            missing = True
    if not force and (missing or _database_stamp() != start):
        # A worker may have published a native ID, deleted or handed off a row
        # while the detail was loading. Discard the old projection and retry once.
        with _lock:
            _catalogs.pop(key, None)
        return read(build, detail, stamp="", conversation=conversation, deck=deck, query=query, page=page,
                    limit=limit, sid=sid, did=did, deck_page=deck_page, focus_executor=focus_executor,
                    focus_owner=focus_owner, list_revision=list_revision, anchor=anchor, force=True)
    for cache_key, full in fresh:
        _remember(_live_rows, cache_key, deepcopy(full), 100)
    return state
