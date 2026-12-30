"""Send monitor-owned sessions to the workspace registry in the DSH desktop process."""

import codecs
import json
import hashlib
import os
from pathlib import Path
import re
import tempfile
import time

if __package__:
    from ._yaml import Document, YAMLError
    from .monitor_language import localize
    from .codex_paths import dsh_home
    from .dispatch_log import retry_sharing
else:
    from _yaml import Document, YAMLError
    from monitor_language import localize
    from codex_paths import dsh_home
    from dispatch_log import retry_sharing


def home():
    return dsh_home(resolve=False)


def workspace_records(data):
    """Resolve the primary directory from one DSH registry snapshot."""
    tables = data.get("tables") if isinstance(data, dict) else None
    if not isinstance(tables, dict) or not isinstance(tables.get("workspaces"), dict):
        return
    environments = tables.get("environments")
    for wid, row in tables["workspaces"].items():
        if not isinstance(row, dict):
            continue
        directory = row.get("path")
        if "defaultEnvironmentId" in row:
            # DSH 0.4 uses the first resource. Never substitute an extra root
            # or a stale legacy path when the selected environment is missing.
            eid = row["defaultEnvironmentId"]
            if not isinstance(eid, str) or not eid or not isinstance(environments, dict):
                continue
            env = environments.get(eid)
            resources = env.get("resources") if isinstance(env, dict) else None
            if not isinstance(resources, list) or not resources or not isinstance(resources[0], dict):
                continue
            if resources[0].get("kind") != "dir":
                continue
            directory = resources[0].get("path")
        if isinstance(directory, str) and directory and "\0" not in directory:
            yield wid, dict(row, path=directory)


_UNSET = object()


def atomic_write(path, content, *, expected=_UNSET):
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        def replace():
            # A sharing violation can last longer than a user edit.
            if expected is not _UNSET:
                try:
                    current = path.read_bytes()
                except FileNotFoundError:
                    current = None
                if path.is_symlink() or current != expected:
                    raise ValueError(f"File changed during write: {path}")
            os.replace(tmp, path)
        retry_sharing(replace)
    finally:
        tmp.unlink(missing_ok=True)


def enqueue(session_id, cwd, title, **options):
    if not re.fullmatch(r"session-[A-Za-z0-9_-]{1,128}", session_id or ""):
        return
    pending = home() / "antigravity-monitor" / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    payload = dict(session=session_id, cwd=str(cwd), title=title, **options)
    atomic_write(pending / (session_id + ".json"), json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def request_title(workspace_id, previous, title):
    if not re.fullmatch(r"[a-fA-F0-9-]{36}", workspace_id):
        return
    pending = home() / "antigravity-monitor/pending"
    content = json.dumps(
        dict(workspace=workspace_id, previous=previous, title=title), ensure_ascii=False
    ).encode("utf-8")
    token = hashlib.sha256(content).hexdigest()[:16]
    path = pending / f"name-{workspace_id}-{token}.json"
    try:
        if path.read_bytes() == content:
            return
    except FileNotFoundError:
        pass
    pending.mkdir(parents=True, exist_ok=True)
    atomic_write(path, content)


GROUP_START = "# BEGIN antigravity-codex-monitor workspace groups"
GROUP_END = "# END antigravity-codex-monitor workspace groups"
PLUGIN_ENTRY_ID = "antigravity-monitor-workspaces"
REVISION = re.compile(r"[a-f0-9]{20}")
DESKTOP_DIR = "desktop-bridge"


def _bridge_files(staged):
    scripts = staged / "scripts"
    files = sorted([*scripts.glob("dsh-*.mjs"), *(scripts / "monitor-view").glob("*")])
    digest = hashlib.sha256()
    content = {}
    for path in files:
        if not path.is_file() or path.suffix not in (".js", ".mjs", ".json"):
            continue
        rel = path.relative_to(scripts)
        data = path.read_bytes()
        digest.update(rel.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
        content[rel] = data
    if Path("monitor-view/host.mjs") not in content or Path("dsh-session.mjs") not in content:
        raise ValueError("Missing Monitor desktop bridge")
    return digest.hexdigest()[:20], content


def stage_desktop_bridge(staged):
    """Give Cordis a fresh entry ID and Node a fresh URL for every local import."""
    revision, content = _bridge_files(staged)
    bundle = staged / DESKTOP_DIR
    for rel, data in content.items():
        path = bundle / revision / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (bundle / "revision").write_text(revision, encoding="ascii")
    return revision


def installed_revision(plugin):
    try:
        value = (plugin / DESKTOP_DIR / "revision").read_text(encoding="ascii")
    except FileNotFoundError:
        return ""
    if not REVISION.fullmatch(value):
        raise ValueError("Invalid Monitor desktop bridge revision")
    return value


def bridge_descriptor(data_home):
    path = data_home / "antigravity-monitor/bridge.json"
    try:
        if path.is_symlink() or (os.name != "nt" and path.stat().st_mode & 0o077):
            return None
        desc = json.loads(path.read_bytes())
        if desc.get("version") == 1 and time.time() - path.stat().st_mtime < 15:
            return desc
    except (OSError, AttributeError, ValueError):
        pass
    return None


def wait_for_revision(data_home, revision, timeout=10):
    # The desktop watches its profile patch with a write-stability delay.
    deadline = time.monotonic() + timeout
    while True:
        host = bridge_descriptor(data_home)
        if host and host.get("bridgeRevision") == revision:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(.15)


def _parse(text):
    try:
        doc = Document(text)
        node = doc.get_single_node()
        if node and node.id != "sequence" and not (node.id == "scalar" and node.value == ""):
            raise ValueError("cordis.patch.yml: expected a list of patches")
        return node if node and node.id == "sequence" else None
    except (YAMLError, RecursionError) as error:
        raise ValueError("cordis.patch.yml: cannot safely parse desktop patches") from error


def _mapping(node):
    if node.id != "mapping":
        return {}
    fields = {k.value: v for k, v in node.value if k.id == "scalar"}
    if len(fields) != len(node.value):
        raise ValueError("cordis.patch.yml: ambiguous patch keys")
    return fields


def _entries(root):
    for row in root.value if root else ():
        fields = _mapping(row)
        children = fields.get("insert")
        if children and children.id == "sequence":
            for item in children.value:
                fields = _mapping(item)
                key = fields.get("id")
                if key and key.id == "scalar" and (key.value == PLUGIN_ENTRY_ID or (
                        key.value.startswith(PLUGIN_ENTRY_ID + "-") and
                        REVISION.fullmatch(key.value[len(PLUGIN_ENTRY_ID) + 1:]))):
                    yield row, children, item, getattr(fields.get("name"), "value", "")


def _end(node):
    # Block collections end at the next token, past unrelated comments.
    if node.id == "scalar" or node.flow_style or not node.value:
        return node.end_mark.index
    return _end(node.value[-1][1] if node.id == "mapping" else node.value[-1])


def _remove(text, seq, node):
    a, b = node.start_mark.index, _end(node)
    if not seq.start_mark.index <= a < b <= seq.end_mark.index:
        raise ValueError("cordis.patch.yml: aliased plugin entry")
    if seq.flow_style:
        comma = re.match(r"[ \t\r\n]*,", text[b:])
        if comma:
            b += comma.end()
    else:
        prefix = text[:a]
        dash = re.search(r"(?m)^[ \t]*-[ \t]*(?:\r?\n[ \t]*)?\Z", prefix)
        if not dash:
            raise ValueError("cordis.patch.yml: ambiguous list item")
        a = dash.start()
    rest = re.match(r"[ \t]*\r?\n", text[b:])
    if rest:
        b += rest.end()
    # Keep standalone user comments between fields.
    notes = "".join(line for line in text[a:b].splitlines(True) if line.lstrip().startswith("#"))
    return text[:a] + notes + text[b:]


def _clean(text):
    start, end = re.escape(GROUP_START), re.escape(GROUP_END)
    marker = re.compile(
        r"(?m)(?:^[ \t]*|(?<=\[) )("
        + start
        + "|"
        + end
        + r")(?: \(flow\))?[ \t]*(?:\r?\n|$)|(?<=\])[ \t]+"
        + end
        + r" \(flow\)(?=\r?$)"
    )
    # Do not interpret comment-like text in literal scalars as delimiters.
    root = _parse(text)
    if not root or PLUGIN_ENTRY_ID not in text and GROUP_START not in text:
        return text
    spans = []

    def collect(node, seen):
        if id(node) in seen:
            return
        seen.add(id(node))
        if node.id == "scalar":
            spans.append((node.start_mark.index, node.end_mark.index))
        elif node.id == "sequence":
            for v in node.value:
                collect(v, seen)
        else:
            for k, v in node.value:
                collect(k, seen)
                collect(v, seen)

    collect(root, set())
    for _ in range(64):
        if root is None:
            break
        spans.clear()
        collect(root, set())
        marks = [m for m in marker.finditer(text) if not any(a <= m.start() < b for a, b in spans)]
        entry = next(_entries(root), None)
        if not entry:
            break
        row, children, item, path = entry
        owned = isinstance(path, str) and path.replace("\\", "/").endswith(
            ("/monitor-view/host.mjs", "/dsh-workspaces.mjs")
        )
        if not owned and not (
            any(GROUP_START in m[0] and m.end() <= item.start_mark.index for m in marks)
            and any(GROUP_END in m[0] and m.start() >= _end(item) for m in marks)
            and (not path or str(path).endswith("/host.mjs"))
        ):
            raise ValueError("cordis.patch.yml: conflicting antigravity-monitor-workspaces registration")
        if len(children.value) == 1:
            if len(row.value) != 1:
                raise ValueError("cordis.patch.yml: mixed insert operation")
            text = _remove(text, root, row)
        else:
            text = _remove(text, children, item)
        root = _parse(text)
    if next(_entries(root), None):
        raise ValueError("cordis.patch.yml: too many duplicate registrations")
    spans.clear()
    if root:
        collect(root, set())
    return marker.sub(lambda m: m[0] if any(a <= m.start() < b for a, b in spans) else "", text)


def insert_desktop_group(text, plugin, newline, revision=""):
    # Locate only the root collection. Keep the user's YAML entries, comments,
    # quoting and encoding intact, even when upgrading an older installation
    # whose Python environment has no YAML parser.
    if revision and not REVISION.fullmatch(revision):
        raise ValueError("Invalid Monitor desktop bridge revision")
    name = PLUGIN_ENTRY_ID + ("-" + revision if revision else "")
    base = plugin / DESKTOP_DIR / revision if revision else plugin / "scripts"
    path = (base / "monitor-view/host.mjs").resolve().as_posix()
    offset = 0
    for line in text.splitlines(keepends=True):
        content = line.lstrip(" \t")
        if re.match(r"---(?=\s|$)", content):
            content = content[3:].lstrip(" \t")
        # A sequence may have an explicit tag and/or an anchor before it.
        content = re.sub(r"^(?:(?:&[^\s,\[\]{}]+|!<[^>]+>|![^\s]*)[ \t]+)*", "", content)
        value = content.strip()
        if not value or value.startswith(("#", "%")) or re.fullmatch(r"(?:&\S+|!\S*)", value):
            offset += len(line)
            continue
        if value.startswith("["):
            # A trailing comma is valid even when the original flow list is empty.
            pos = offset + len(line) - len(content) + 1
            entry = {
                "insert": [
                    {
                        "id": name,
                        "name": path,
                        "inject": ["workspaceRegistry", "sessionController"],
                    }
                ]
            }
            addition = newline.join(
                (
                    " " + GROUP_START + " (flow)",
                    json.dumps(entry, ensure_ascii=False) + ",",
                    GROUP_END + " (flow)",
                    "",
                )
            )
            return text[:pos] + addition + text[pos:]
        if re.match(r"-(?:\s|$)", value):
            indent = " " * (len(line) - len(content))
            # Insert ahead of existing entries so edits appended at EOF stay outside
            # the markers and unterminated trailing block scalars stay untouched.
            item = (
                GROUP_START,
                indent + "- insert:",
                indent + f"    - id: {name}",
                indent + "      name: " + json.dumps(path, ensure_ascii=False),
                indent + "      inject: [workspaceRegistry, sessionController]",
                GROUP_END,
                "",
            )
            return text[:offset] + newline.join(item) + text[offset:]
        if re.match(r"\.\.\.(?:\s|$)", value):
            break
        raise ValueError(localize("DSH 桌面配置的根节点须为补丁列表，请检查 cordis.patch.yml。"))
    # An empty document (possibly comments or a document header) is an empty
    # patch list. Leave that list in place when the bridge is later removed.
    prefix = text[:offset]
    if prefix and not prefix.endswith("\n"):
        prefix += newline
    return insert_desktop_group(prefix + "[]" + newline + text[offset:], plugin, newline, revision)


def _peer_content(text):
    """Compare non-Monitor values after editing, including key ordering and scalar tags."""

    def snapshot(node, ancestors):
        if id(node) in ancestors:
            raise ValueError("cordis.patch.yml: recursive alias")
        if node.id == "scalar":
            return node.tag, node.value
        trail = ancestors | {id(node)}
        if node.id == "sequence":
            return node.tag, tuple(snapshot(child, trail) for child in node.value)
        return node.tag, tuple((snapshot(k, trail), snapshot(v, trail)) for k, v in node.value)

    root = _parse(text)
    return tuple(snapshot(item, set()) for item in root.value) if root else ()


def has_registration(raw):
    if not raw:
        return False
    encoding = "utf-16" if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    return next(_entries(_parse(raw.decode(encoding))), None) is not None


def interrupted_registration(plugin, data_home):
    """Recover older releases that could publish plugin.json before registering DSH.

    Only replace an exact, installer-generated entry for this installation.
    An absent, customized, disabled or foreign entry is not an invitation to
    install anything. Never point DSH at a partial or modified generation.
    """
    patch = data_home / "profiles/desktop/cordis.patch.yml"
    revision = installed_revision(plugin)
    if not revision or not patch.is_file() or patch.is_symlink():
        return None
    raw = patch.read_bytes()
    encoding = "utf-16" if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    entries = list(_entries(_parse(raw.decode(encoding))))
    if len(entries) != 1:
        return None
    fields = _mapping(entries[0][2])
    old = fields["id"].value.removeprefix(PLUGIN_ENTRY_ID).removeprefix("-")
    if old == revision:
        return None
    previous = desktop_change(plugin, data_home=data_home, revision=old)
    if not previous or previous[1] != raw or previous[2] != raw:
        return None
    expected, files = _bridge_files(plugin)
    if revision != expected:
        return None
    for rel, data in files.items():
        path = plugin / DESKTOP_DIR / revision / rel
        if path.resolve() != path or not path.is_file() or path.read_bytes() != data:
            return None
    change = desktop_change(plugin, data_home=data_home, revision=revision)
    return change if change and change[1] == raw else None


def desktop_change(plugin, enable=True, *, data_home=None, revision=None):
    profile = (data_home if data_home is not None else home()) / "profiles" / "desktop"
    if not profile.is_dir():
        return False
    patch = profile / "cordis.patch.yml"
    if patch.is_symlink():
        raise ValueError("Refusing to replace a linked desktop profile")
    original = patch.read_bytes() if patch.exists() else None
    raw = original or b""
    bom, encoding = next(
        (
            (b, e)
            for b, e in (
                (codecs.BOM_UTF16_LE, "utf-16-le"),
                (codecs.BOM_UTF16_BE, "utf-16-be"),
                (codecs.BOM_UTF8, "utf-8"),
            )
            if raw.startswith(b)
        ),
        (b"", "utf-8"),
    )
    try:
        text = raw[len(bom) :].decode(encoding)
    except UnicodeError as exc:
        raise ValueError(localize("请将 DSH 配置保存为 UTF-8 或带 BOM 的 UTF-16：{0}", patch)) from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    # Versioned registrations have an exact generator-owned path. Unversioned
    # legacy patches may have been reformatted by DSH (including flow YAML).
    for row, _, item, name in _entries(_parse(text)):
        fields = _mapping(item)
        generation = fields["id"].value.removeprefix(PLUGIN_ENTRY_ID).removeprefix("-")
        inject = fields.get("inject")
        if inject is not None and (inject.id != "sequence" or
                [node.value for node in inject.value] != ["workspaceRegistry", "sessionController"]):
            return False
        if generation:
            expected = plugin / DESKTOP_DIR / generation / "monitor-view/host.mjs"
            if not inject or not isinstance(name, str) or Path(name) != expected:
                return False
        elif inject and isinstance(name, str) and name.replace("\\", "/").endswith("/monitor-view/host.mjs"):
            # An unversioned registration can point at the source installation
            # performing an explicit relocation. Do not adopt another directory.
            trusted = {plugin, Path(__file__).resolve().parent}
            if Path(name) not in {p / "scripts/monitor-view/host.mjs" for p in trusted}:
                return False
    if enable:
        # Additional settings (including disabled, config and conditions)
        # belong to the user. Do not normalize them into an enabled entry.
        for row, _, item, _ in _entries(_parse(text)):
            fields = _mapping(item)
            if set(fields) - {"id", "name", "inject"} or set(_mapping(row)) - {"insert"}:
                return False
    clean = _clean(text)
    if not enable and clean == text:
        return patch, original, raw
    if enable and revision is None:
        revision = installed_revision(plugin)
    result = insert_desktop_group(clean, plugin, newline, revision) if enable else clean
    if not enable and not any(s.strip() and not s.lstrip().startswith("#") for s in result.splitlines()):
        result = result.rstrip() + newline + "[]" + newline
    if len(list(_entries(_parse(result)))) != int(enable):
        raise ValueError("cordis.patch.yml: invalid Monitor registration count")
    if _peer_content(clean) != _peer_content(_clean(result)):
        raise ValueError("cordis.patch.yml: unexpected change to third-party patches")
    return patch, original, bom + result.encode(encoding)


def publish_desktop(change):
    if not change:
        return False
    patch, original, result = change
    if (patch.read_bytes() if patch.exists() else None) != original:
        raise RuntimeError(localize("DSH 配置在安装期间发生了变化，请重试：{0}", patch))
    if result != (original or b""):
        if original:
            folder = patch.parents[2] / "antigravity-monitor" / "backups"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup = folder / ("desktop-" + hashlib.sha256(original).hexdigest() + ".yml")
            if not backup.exists():
                atomic_write(backup, original)
            if backup.read_bytes() != original or patch.read_bytes() != original:
                raise RuntimeError("cordis.patch.yml: backup or source changed")
        atomic_write(patch, result, expected=original)
    return True


def configure_desktop(plugin, enable=True, *, data_home=None):
    return publish_desktop(desktop_change(plugin, enable, data_home=data_home))
