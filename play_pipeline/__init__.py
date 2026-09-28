"""play-pipeline — the Play Console flow (create app, App content, listing, release)
as one installable command that opens the dashboard. See RELEASE.md for shipping."""

__version__ = "0.0.6"

import os as _os
import sys as _sys


def _drop_launcher_zip() -> None:
    """Take play-pipeline.exe off sys.path when this process was started from it.

    pip's Windows launcher runs `python play-pipeline.exe`: the .exe is also a zip
    holding __main__.py, and Python puts it first on sys.path. importlib.metadata
    (our own lookups, and pydantic's plugin scan when a model is first built) opens
    every zip on sys.path and keeps it open for the life of the process
    (importlib.metadata.FastPath is lru_cached and holds a zipfile.Path). That open
    handle, not the running launcher, is what made Windows refuse to move the .exe
    (WinError 32): measured on windows-latest, run 35996424001: a running .exe with
    no Python handle can be renamed; the same .exe run by python cannot. __main__ is
    already loaded from the zip, so nothing needs it on sys.path afterwards."""
    main_file = getattr(_sys.modules.get("__main__"), "__file__", None) or ""
    for entry in list(_sys.path):
        if (isinstance(entry, str) and entry.lower().endswith(".exe") and _os.path.isfile(entry)
                and _os.path.normcase(main_file).startswith(_os.path.normcase(entry) + _os.sep)):
            _sys.path.remove(entry)
            _sys.path_importer_cache.pop(entry, None)


_drop_launcher_zip()
