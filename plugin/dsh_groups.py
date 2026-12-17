"""Send monitor-owned sessions to the workspace registry in the DSH desktop process."""

import codecs
import json
import hashlib
import os
from pathlib import Path
import re
import tempfile

if __package__:
    from .monitor_language import localize
    from .codex_paths import dsh_home
    from .dispatch_log import retry_sharing
else:
    from monitor_language import localize
    from codex_paths import dsh_home
    from dispatch_log import retry_sharing


def home():
    return dsh_home(resolve=False)


def atomic_write(path, content):
    fd, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        retry_sharing(os.replace, tmp, path)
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
if __package__:
    from ._yaml import Document, YAMLError
else:
    from _yaml import Document, YAMLError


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
                if fields.get("id") and fields["id"].value == PLUGIN_ENTRY_ID:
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


def insert_desktop_group(text, plugin, newline):
    # Locate only the root collection. Keep the user's YAML entries, comments,
    # quoting and encoding intact, even when upgrading an older installation
    # whose Python environment has no YAML parser.
    path = (plugin / "scripts/monitor-view/host.mjs").resolve().as_posix()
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
                        "id": PLUGIN_ENTRY_ID,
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
                indent + f"    - id: {PLUGIN_ENTRY_ID}",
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
    return insert_desktop_group(prefix + "[]" + newline + text[offset:], plugin, newline)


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


def desktop_change(plugin, enable=True, *, data_home=None):
    profile = (data_home if data_home is not None else home()) / "profiles" / "desktop"
    if not profile.is_dir():
        return False
    patch = profile / "cordis.patch.yml"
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
    clean = _clean(text)
    if not enable and clean == text:
        return patch, original, raw
    result = insert_desktop_group(clean, plugin, newline) if enable else clean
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
        atomic_write(patch, result)
    return True


def configure_desktop(plugin, enable=True, *, data_home=None):
    return publish_desktop(desktop_change(plugin, enable, data_home=data_home))
