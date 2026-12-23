"""Use source for Monitor's own modules even when an old timestamp .pyc matches."""
from importlib.machinery import FileFinder, SourceFileLoader, SOURCE_SUFFIXES
from pathlib import Path
import sys


class _MonitorLoader(SourceFileLoader):
    def get_code(self, fullname):
        # -B only prevents writes. Reading timestamp-based bytecode would allow
        # equal-length edits in the same second to run the previous generation.
        return self.source_to_code(self.get_data(self.path), self.path)


def use_source():
    """Affect only this plugin's source directories, never the SDK or user paths."""
    root = Path(__file__).resolve().parent
    # FileFinder is cached by the exact search string. Windows can preserve
    # the caller's casing in sys.path even when __file__ resolves differently.
    # Use one finder for aliases of the same directory. Its canonical path
    # also keeps package imports (including _yaml) on the source-only loader.
    for path in (root, root / "_yaml"):
        if path.is_dir() and not path.is_symlink():
            key = str(path)
            sys.path_importer_cache[key] = FileFinder(key, (_MonitorLoader, SOURCE_SUFFIXES))
    finder = sys.path_importer_cache[str(root)]
    for index, entry in enumerate(sys.path):
        if not isinstance(entry, str) or not entry:
            continue
        alias = Path(entry)
        if index and alias not in (root, root.parent):
            continue
        try:
            resolved = alias.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved == root:
            sys.path_importer_cache[entry] = finder
        elif resolved == root.parent:
            # install.py imports the plugin as a package.
            sys.path_importer_cache[str(alias / root.name)] = finder
