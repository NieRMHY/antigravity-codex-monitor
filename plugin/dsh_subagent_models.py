"""Project Desktop's plain child-route data into a single Monitor invocation."""
import json
from pathlib import Path

from codex_paths import dsh_home
from dsh_groups import _mapping, _parse

SETTING = 'subagent-model-selection-settings'


def _rows(path):
    try:
        with path.open('rb') as source:
            raw = source.read(2**20 + 1)
    except FileNotFoundError:
        return
    if len(raw) > 2**20:
        raise ValueError('Oversized DSH profile')
    root = _parse(raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'))
    for node in root.value if root else ():
        row = _mapping(node)
        if 'insert' in row:
            if row['insert'].id != 'sequence':
                raise ValueError('Invalid insert')
            for item in row['insert'].value:
                yield _mapping(item)
        else:
            yield row


def _route(node):
    fields = _mapping(node)
    if set(fields) != {'provider', 'model'}:
        raise ValueError('Expected an exact child route')
    result = {}
    for key, v in fields.items():
        if (v.id != 'scalar' or v.tag != 'tag:yaml.org,2002:str' or not v.value.strip()
                or v.value.strip() != v.value or any(ord(c) < 32 for c in v.value)
                or (not v.style and v.value.lower() in ('null', '~', 'false', 'true'))):
            raise ValueError('Invalid child route')
        result[key] = v.value
    return result


def _config(row):
    config = _mapping(row['config'])
    flag = config.get('enabled')
    if (not flag or flag.id != 'scalar' or flag.style or flag.value.lower() != 'true'
            or flag.tag not in ('tag:yaml.org,2002:str', 'tag:yaml.org,2002:bool')
            or 'disabled' in row and row['disabled'].value != 'false'):
        return None
    models = config['allowedModels']
    if models.id != 'sequence' or not models.value:
        return None
    routes = [_route(m) for m in models.value]
    if len({(r['provider'], r['model']) for r in routes}) != len(routes):
        return None
    result = dict(enabled=True, allowedModels=routes)
    if 'defaultModel' in config and config['defaultModel'].id == 'mapping':
        result['defaultModel'] = _route(config['defaultModel'])
    return result


def inherited(profile, env):
    """An explicit local or common row, including disabled/empty, always wins."""
    home = dsh_home(env)
    try:
        for directory in (home, home/'profiles'/profile):
            for row in _rows(directory/'cordis.patch.yml'):
                key = getattr(row.get('id'), 'value', '')
                if key == SETTING:
                    return None
                if profile == 'headless' and key == 'tool-subagent':
                    # Cordis replaces the entire tool config on a targeted patch.
                    return None
        rows = [r for r in _rows(home/'profiles/desktop/cordis.patch.yml')
                if getattr(r.get('id'), 'value', '') == SETTING]
        return _config(rows[0]) if len(rows) == 1 else None
    except (OSError, ValueError, KeyError, RecursionError):
        # Do not guess at ambiguous YAML or execute Desktop expressions.
        return None


def apply(args, profile, private, env):
    config = inherited(profile, env)
    if not config:
        return
    row = dict(id=SETTING, config=config)
    overlay = [row]
    if profile == 'headless':
        # The standalone profile ships the spawn tool without the settings
        # service or route arguments. Fork must keep its original parent.
        row['name'] = '@deepseek-ai/dsh-tool-subagent/model-selection-settings'
        overlay = [dict(insert=[row]), dict(id='tool-subagent',
                   config=dict(provider='spawn', toolName='subagent', modelSelection=True, modelDiscovery=True))]
    path = Path(private)/'monitor-child-models.yml'
    with path.open('x', encoding='utf8') as stream:
        json.dump(overlay, stream, ensure_ascii=False)
    args.extend(['--patch', str(path)])
