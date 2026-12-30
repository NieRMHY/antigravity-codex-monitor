"""Project-scoped native session discovery and continuation routing."""
from pathlib import Path
import json
import hmac
import secrets
import re
import time

import dsh_options
import rollout_compat
from codex_paths import codex_home

UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)
WARNING = "Recent Codex activity. Exit other CLI sessions, including idle prompts, before resuming."


def _directory(value):
    from dispatch_workspace import workspace_path
    if not isinstance(value, (str, Path)):
        raise ValueError("Missing session directory")
    path = workspace_path(value)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Expected an existing absolute session directory")
    return workspace_path(path.resolve(strict=True))


def _files(sid=""):
    root = codex_home() / "sessions"
    if not root.is_dir() or root.resolve() != root:
        return
    for file in root.rglob("rollout-*-" + (sid or "*") + ".jsonl"):
        try:
            if file.is_file() and file.resolve(strict=True) == file:
                yield file.stat().st_mtime_ns, file
        except (OSError, RuntimeError):
            continue


def _rollout(file, modified):
    # Limit reads even for malformed files and unusually large first messages.
    with file.open("rb") as stream:
        row = json.loads(stream.readline(4 << 20))
        meta = row["payload"]
        sid = meta["id"]
        if (row["type"] != "session_meta" or not UUID.fullmatch(sid)
                or not file.name.endswith("-" + sid + ".jsonl") or meta.get("parent_thread_id")
                or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]):
            raise ValueError("Not a Codex root session")
        cwd = _directory(meta["cwd"])
        prompt = ""
        while stream.tell() < 8 << 20:
            line = stream.readline(2 << 20)
            if not line or not line.endswith(b"\n"):
                break
            event = json.loads(line)
            p = event.get("payload") or {}
            if event.get("type") == "event_msg" and p.get("type") == "user_message":
                text = p.get("message", "")
            elif event.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
                text = rollout_compat.message_text(p)
            else:
                continue
            if (not isinstance(text, str) or not text.strip() or rollout_compat.is_user_context(text)
                    or text.lstrip().startswith(("# AGENTS.md instructions", "<environment_context>", "<user_instructions>",
                                                "<permissions instructions>", "<system-reminder>", "<app-context>"))):
                continue
            prompt = " ".join(text.split())[:180]
            break
    return dict(session_id=sid, cwd=str(cwd), updated_ms=modified // 1_000_000, prompt=prompt,
                warning=WARNING if time.time_ns() - modified < 120_000_000_000 else "")


def list_codex(cwd, offset=0, limit=30):
    project = _directory(cwd)
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Invalid page")
    rows = []
    for modified, file in sorted(_files(), reverse=True):
        try:
            item = _rollout(file, modified)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            continue
        if Path(item["cwd"]).is_relative_to(project):
            rows.append(item)
            if len(rows) > offset + limit:
                break
    return dict(sessions=rows[offset:offset+limit], next_offset=offset+limit if len(rows)>offset+limit else None)


def codex_session(sid, cwd):
    if not UUID.fullmatch(sid):
        raise ValueError("Invalid Codex session ID")
    files = list(_files(sid))
    if len(files) != 1:
        raise ValueError("Expected one local Codex rollout for this session")
    try:
        item = _rollout(files[0][1], files[0][0])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        raise ValueError("Invalid Codex rollout or original cwd") from exc
    if item["session_id"] != sid or (cwd and _directory(cwd) != Path(item["cwd"])):
        raise ValueError("Use the original Codex cwd or omit cwd")
    return item


# Opening a session is not evidence that the executor processed the prompt.
_ACCEPTED = """(status='completed' OR json_extract(trace,'$.prompt_received')=1
    OR native_turn_id IS NOT NULL OR json_extract(trace,'$.dsh_delivery') IN ('accepted','finished')
    OR (status<>'running' AND json_extract(trace,'$.initiated_by') IS NULL))"""


def latest(db, executor, sid):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 9:
        return None
    return db.execute(f"""SELECT * FROM jobs WHERE executor=? AND started IS NOT NULL
        AND (native_session_id=? OR json_extract(trace,'$.session_id')=?) AND {_ACCEPTED}
        ORDER BY started DESC,rowid DESC LIMIT 1""", (executor,sid,sid)).fetchone()


def bound_sessions(ledger):
    """A Goal can own a session without ever starting the ordinary scheduler."""
    source = """SELECT sid,owner FROM sessions
                WHERE profile=(SELECT value FROM metadata WHERE key='instance')"""
    if ledger.execute("SELECT 1 FROM sqlite_master WHERE name='goal_bindings'").fetchone():
        source += """ UNION ALL SELECT sid,owner FROM goal_bindings g
                       WHERE NOT EXISTS(SELECT 1 FROM sessions s WHERE s.sid=g.sid)"""
    return source


def bindings(ledger, sid=None):
    if ledger is None:
        return
    sql = """SELECT sid,owner,coalesce((SELECT value FROM metadata WHERE key='owner-version/'||sid),1)
             FROM (""" + bound_sessions(ledger) + ")"
    if sid is not None:
        sql += " WHERE sid=?"
    for session, owner, version in ledger.execute(sql, () if sid is None else (sid,)):
        yield session, owner, int(version)


def binding(ledger, sid):
    if sid:
        for _, owner, version in bindings(ledger, sid):
            return owner, version
    return "", 0


def current(db, executor, sid, ledger=None):
    if executor == "dsh":
        owner, version = binding(ledger, sid)
        if owner:
            return owner, version
    prior = latest(db, executor, sid)
    if not prior:
        return "", 0
    return prior["conversation"], int(json.loads(prior["trace"]).get("owner_revision", 1))


def _project_chats(*owners):
    """Use the App record first for each chat, just as for folder discovery."""
    chats = {}
    for rows in dsh_options.conversation_bindings(*owners):
        for key, row in rows.items():
            chats.setdefault(key, row)
        if owners and len(chats) == len(owners):
            break
    return {key: row for key,row in chats.items() if isinstance(row[1],str) and UUID.fullmatch(row[1])}


def _shared_project(initiator, owner):
    chats = _project_chats(initiator, owner)
    if initiator not in chats or owner not in chats:
        return None
    uris, project = chats[initiator]
    peer = chats[owner][1]
    if project.lower() != peer.lower():
        raise ValueError("The native session is outside the current project. Check the chat and workspace.")
    return project, uris


def _folderless_peer(project, uris, prior, directory):
    """A shared project without folders proves membership only for the verified session."""
    try:
        # Missing or stale folder paths are not a folderless project.
        if json.loads(uris or '[]') != []:
            return False
        config = Path.home()/'.gemini/config/projects'/(project+'.json')
        data = json.loads(config.read_bytes())
        if data.get('id', project) != project:
            return False
        resources = data['projectResources'].get('resources', [])
        if not isinstance(resources, list) or any(not isinstance(r, dict) or 'folderUri' in r for r in resources):
            return False
        trace = json.loads(prior['trace'])
        accepted = (prior['status']=='completed' or trace.get('prompt_received') or prior['native_turn_id']
                    or trace.get('dsh_delivery') in ('accepted','finished'))
        return bool(accepted) and directory == _directory(trace.get('workdir'))
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return False


def check_project(db, initiator, directory, prior=None, *, require=False, owner=None):
    """Prefer explicit folders. A first reply can use the selected session's exact directory."""
    path = _directory(directory)
    roots = list(dsh_options.bound_folders(initiator))
    if require and (owner or prior is not None):
        recipient = owner or prior['conversation']
        shared = _shared_project(initiator, recipient) if recipient != initiator else None
        if not roots and shared and prior is not None and _folderless_peer(*shared, prior, path):
            return
    elif require and not roots and db:
        # The standalone native picker has a directory but no session ID yet.
        # Only list an exact, completed workdir from this same host project.
        chats = _project_chats()
        if initiator in chats:
            uris, project = chats[initiator]
            for job in db.execute("""SELECT conversation,status,trace FROM jobs WHERE started IS NOT NULL
                    AND status='completed' AND json_extract(trace,'$.workdir')=?""",(str(path),)):
                peer = chats.get(job['conversation'])
                if peer and peer[1].lower() == project.lower() and _folderless_peer(project, uris, job, path):
                    return
    if not roots and db:
        for row in db.execute("""SELECT DISTINCT coalesce(nullif(workspace_source,''),nullif(cwd,''),
                json_extract(trace,'$.workdir')) FROM jobs WHERE conversation=? AND started IS NOT NULL
                AND status='completed'""",(initiator,)):
            if row[0] and Path(row[0]).is_absolute() and Path(row[0]).is_dir():
                roots.append(Path(row[0]).resolve())
    if prior and prior["workspace_checkout"] and prior["workspace_source"]:
        checkout = Path(prior["workspace_checkout"]).resolve()
        if path.is_relative_to(checkout):
            path = _directory(prior["workspace_source"])
    if (roots or require) and not any(path.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError("The native session is outside the current project. Check the chat and workspace.")


def choice(value):
    if value not in (None, "switch", "keep"):
        raise ValueError("ownership must be switch or keep")
    return value or "switch"


def resume_stamp(prior, binding):
    """Pin both ledgers across a slow native lookup."""
    if not prior:
        return (None,) + binding
    trace = json.loads(prior["trace"])
    return (prior["id"], prior["attempt_id"], prior["conversation"], prior["status"],
            trace.get("owner_revision", 1), trace.get("workdir"), trace.get("workspace_plan")) + binding


def _recorded_dsh_resume(prior, sid, evidence, bound, bound_cwd):
    """Only explicitly inspected Monitor sessions can cross a project boundary."""
    if evidence.get("session_id") != sid:
        raise ValueError("Unverified DSH session")
    directory = _directory(evidence["workdir"])
    if bound_cwd:
        # Native automation records identity(dir), not just a path. Older
        # ledgers can contain a plain path. The native bridge validates dev/ino.
        if bound_cwd.lstrip().startswith("{"):
            bound_cwd = json.loads(bound_cwd).get("dir")
        if not bound_cwd or Path(bound_cwd) != directory or _directory(bound_cwd) != directory:
            raise ValueError("The bound DSH working directory changed.")
    if prior is None:
        return bool(bound and bound_cwd)
    trace = json.loads(prior["trace"])
    if trace.get("handoff_from") == sid:
        raise ValueError("The DSH session has moved. Select its current session ID.")
    if not (bound or prior["status"] == "completed" or prior["native_turn_id"]
            or trace.get("prompt_received") or trace.get("dsh_delivery") in ("accepted", "finished")):
        return False
    if _directory(trace.get("workdir")) != directory:
        raise ValueError("Unverified DSH working directory")
    if trace.get("workspace_plan"):
        import dispatch_workspace as workspace
        plan = workspace.WorkspacePlan.from_record(trace["workspace_plan"])
        if plan.directory != directory:
            raise ValueError("The recorded DSH checkout changed.")
        workspace.check_plan(plan)
    return True


def decision(db, initiator, executor, sid, ownership, expected, origin, *, parent="", evidence=None):
    import routing
    import dsh_automation
    how = choice(ownership)
    if executor == "dsh":
        with dsh_automation.ledger() as ledger:
            owner, version = current(db, executor, sid, ledger)
            bound, bound_version = binding(ledger, sid)
            bound_cwd = ledger.execute("""SELECT cwd FROM sessions WHERE sid=? AND owner=?
                    AND profile=(SELECT value FROM metadata WHERE key='instance')""",
                    (sid,bound)).fetchone() if bound else None
    else:
        owner, version = current(db, executor, sid)
        bound, bound_version = "", 0
    if expected is not None and (type(expected) is not int or expected != version):
        raise routing.ParentRevisionError("Session ownership changed. Refresh and choose again.")
    other = bool(owner and owner != initiator)
    if other and origin == "panel" and (ownership is None or expected is None):
        raise routing.ParentRevisionError("Choose whether to switch ownership or keep the current recipient.")
    prior = latest(db, executor, sid)
    recorded = False
    if other or evidence:
        if not evidence:
            raise ValueError("Refresh and verify this native session before resuming.")
        if executor == "dsh" and evidence.get("stamp"):
            if evidence["stamp"] != resume_stamp(prior, (bound, bound_version)):
                raise routing.ParentRevisionError("DSH session changed during inspection. Refresh and choose again.")
            recorded = _recorded_dsh_resume(prior, sid, evidence, bound, bound_cwd and bound_cwd[0])
        if not recorded:
            check_project(db, initiator, evidence["workdir"], prior, require=other, owner=owner)
    receiver = owner if how == "keep" and owner else initiator
    route = dict(initiated_by=initiator, ownership=how, previous_owner=owner, recipient=receiver,
                 owner_revision=version+int(owner!=receiver), expected_owner_revision=version,
                 selected_parent=parent, route_session=sid, route_executor=executor,
                 bound_owner=bound, bound_version=bound_version)
    if evidence:
        route["verified_directory"] = evidence["workdir"]
        if recorded:
            route["recorded_dsh_resume"] = True
        if evidence.get("warning"):
            route["session_warning"] = evidence["warning"]
    return route


def replay(trace, initiator, ownership, sid, parent=""):
    route = trace.get("session_route") or {}
    if route:
        if (route["initiated_by"] != initiator or choice(ownership) != route["ownership"]
                or route["route_session"] != sid or parent != route.get("selected_parent","")):
            raise ValueError("Dispatch ID already used with another session, initiator or ownership choice")
    elif ownership == "keep":
        raise ValueError("Dispatch ID predates this ownership choice")
    return route


def stamp(db, did, route):
    if route:
        db.execute("UPDATE jobs SET trace=? WHERE id=?", (json.dumps({
            "initiated_by":route["initiated_by"], "owner_revision":route["owner_revision"],
            "session_route":route}), did))


def trace_fields(trace):
    return {k:trace[k] for k in ("session_route","initiated_by","owner_revision") if k in trace}


def follow(db, did, route):
    if not route:
        return
    receiver = route["recipient"]
    import event_followup
    if receiver != route["initiated_by"] or (route["previous_owner"] and receiver != route["previous_owner"]
            and event_followup.available(db, receiver)):
        # A cross-chat receipt must survive a temporarily disconnected recipient.
        event_followup.install_schema(db)
        db.execute("INSERT OR IGNORE INTO event_watches(dispatch,owner) VALUES(?,?)", (did,receiver))

def annotated(executor, result):
    import routing
    import dsh_automation
    with routing.connection() as db, dsh_automation.ledger() as ledger:
        for row in result.get("sessions",[]):
            row["session_owner"], row["owner_revision"] = current(db,executor,row["session_id"],ledger)
    titles = chat_titles(result)
    for row in result.get("sessions", []):
        if row.get("session_owner") in titles:
            row["owner_title"] = titles[row["session_owner"]]
    return result


def discover(executor, cwd, offset, limit):
    import dsh_native
    if executor == "codex":
        result = list_codex(cwd,offset,limit)
    elif executor == "dsh":
        result = dsh_native.query("sessions", cwd=cwd, offset=offset, limit=limit)
    else:
        raise ValueError("Choose Codex or DSH")
    return annotated(executor,result)


# Standalone panels have no App context. Issue handles for displayed chats
# and their host-confirmed project peers. Revalidate before dispatch.
_web_key = secrets.token_bytes(32)


def web_token(owner, project=""):
    identity = owner if not project else project.lower()+"\0"+owner
    return hmac.digest(_web_key,identity.encode(),"sha256").hex()


def web_chats(state):
    import routing
    chats = {}
    for session in state["sessions"]:
        for item in [session,*session.get("turns",[])]:
            owner = item.get("conversation_id")
            if owner:
                chats[owner] = web_token(owner)
    if chats:
        members = _project_chats()
        projects = {members[c][1].lower() for c in chats if c in members}
        for owner, (_, project) in members.items():
            if project.lower() in projects and owner not in chats and routing.is_identity(owner):
                chats[owner] = web_token(owner, project)
    return chats


def web_owner(data, *, allow_peer=True):
    import routing
    owner = routing.identity(data.get("conversation_id"))
    token = data.get("chat_token")
    if not isinstance(token,str) or not token.isascii():
        raise ValueError("Refresh the browser panel and select the initiating chat")
    with routing.connection() as db:
        if db and hmac.compare_digest(web_token(owner),token):
            if db.execute("SELECT 1 FROM jobs WHERE conversation=? AND started IS NOT NULL", (owner,)).fetchone():
                return owner
        elif db and allow_peer:
            members = _project_chats()
            if owner in members:
                project = members[owner][1]
                if hmac.compare_digest(web_token(owner,project),token):
                    for (peer,) in db.execute("SELECT DISTINCT conversation FROM jobs WHERE started IS NOT NULL"):
                        if peer in members and members[peer][1].lower() == project.lower():
                            return owner
    raise ValueError("Refresh the browser panel and select the initiating chat")


def title_stamp():
    from workspace_names import summary_db
    stamps = []
    root = Path.home()/".gemini"
    cli = root/"antigravity-cli/conversation_summaries.db"
    sources = [summary_db(), Path(str(summary_db())+"-wal"), cli, Path(str(cli)+"-wal")]
    try:
        sources.extend(sorted(p for p in (root/"config/projects").glob("*.json") if UUID.fullmatch(p.stem)))
    except OSError:
        pass
    for path in sources:
        try:
            st = path.stat()
            stamps.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            stamps.append(None)
    return stamps


def history_owners(db, keys):
    """The same accepted native heads as current(), after applying active ledger bindings."""
    owners = {}
    for executor in ("codex", "dsh"):
        ids = sorted(sid for kind, sid in keys if kind == executor and sid)
        for start in range(0, len(ids), 300):
            batch = ids[start:start+300]
            slots = ",".join("?" for _ in batch)
            rows = db.execute(f"""SELECT native_session_id,json_extract(trace,'$.session_id'),conversation,
                coalesce(json_extract(trace,'$.owner_revision'),1) FROM jobs
                WHERE executor=? AND started IS NOT NULL AND (native_session_id IN ({slots})
                OR json_extract(trace,'$.session_id') IN ({slots})) AND {_ACCEPTED}
                ORDER BY started DESC,rowid DESC""", (executor, *batch, *batch))
            for native, recorded, cid, revision in rows:
                for sid in (native, recorded):
                    if (executor, sid) in keys:
                        owners.setdefault((executor, sid), (cid, int(revision)))
    return owners


def history_projects(state):
    """Project labels are for grouping only. Never infer membership from a checkout."""
    owners = {s.get("conversation_id") for s in state.get("sessions", [])}
    owners.update(t.get("session_owner") for s in state.get("sessions", []) for t in s.get("turns", []))
    owners.discard(None)
    owners.discard("")
    projects, labels = {}, {}
    if owners:
        for cid, (_, pid) in _project_chats(*sorted(owners)).items():
            if pid not in labels:
                title = ""
                try:
                    data = json.loads((Path.home()/".gemini/config/projects"/(pid+".json")).read_bytes())
                    if str(data.get("id", pid)).lower() == pid.lower():
                        title = data.get("name") or data.get("title") or data.get("displayName") or ""
                except (OSError, ValueError, AttributeError):
                    pass
                labels[pid] = {"id": pid.lower(), "name": " ".join(title.split())[:120] if isinstance(title, str) else ""}
            projects[cid] = labels[pid]
    return projects


def chat_titles(state):
    """Only fetch titles for visible routes. Never include a fallback prompt."""
    from contextlib import closing
    import sqlite3
    from workspace_names import summary_db
    ids = set(state.get("chat_tokens", {}))
    ids.add(state.get("conversation_id"))
    for session in state.get("sessions", []):
        for row in [session, *session.get("turns", [])]:
            ids.update(row.get(k) for k in ("conversation_id", "session_owner", "initiated_by"))
            workspace = row.get("workspace") or {}
            ids.update(peer.get("conversation_id") for peer in
                       (workspace.get("active") or workspace.get("related") or []))
    ids = sorted(x for x in ids if isinstance(x, str) and x)
    if not ids:
        return {}
    try:
        titles = {}
        for database in (summary_db(), Path.home()/".gemini/antigravity-cli/conversation_summaries.db"):
            if len(titles) == len(ids) or not database.is_file():
                continue
            try:
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                    db.text_factory = lambda b: b.decode("utf-8", "replace")
                    for start in range(0, len(ids), 300):
                        group = ids[start:start+300]
                        marks = ",".join("?" for _ in group)
                        for key, title in db.execute(f"SELECT conversation_id,title FROM conversation_summaries WHERE conversation_id IN ({marks})", group):
                            if isinstance(title, str) and title.strip():
                                titles.setdefault(key, " ".join(title.split())[:512])
            except sqlite3.Error:
                continue
        return titles
    except (sqlite3.Error, OSError, ValueError):
        return {}
