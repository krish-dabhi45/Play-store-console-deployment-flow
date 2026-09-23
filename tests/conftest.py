"""Suite-wide guard: no test may start the real `python -m playconsole`.

playconsole drives the signed-in Chrome through the CDP relay and writes to the live
Play Console — creating apps, saving App content. A test that forgets to stub the
app stage (cli._create_shell / cli._push_content) would do that for real with the
repo's .env; on 2026-09-23 test_e2e_flow pushed App content to bz.relay.app because
the example input carries a real app_id. This fails such a test instead.
"""
import subprocess

import pytest


def _spawns_playconsole(argv) -> bool:
    if isinstance(argv, (str, bytes)):
        argv = str(argv).split()
    parts = [str(x) for x in (argv or [])]
    return any(p == "playconsole" or p.startswith("playconsole.") for p in parts)


def _refuse(argv):
    raise AssertionError(
        f"a test tried to run the real playconsole ({' '.join(map(str, argv))}); it would "
        "write to the live Play Console. Stub cli._create_shell / cli._push_content.")


@pytest.fixture(autouse=True)
def _no_real_playconsole(monkeypatch):
    real_run, real_popen = subprocess.run, subprocess.Popen

    def run(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args")
        if _spawns_playconsole(argv):
            _refuse(argv)
        return real_run(*args, **kwargs)

    class Popen(real_popen):                      # a subclass, so isinstance() still holds
        def __init__(self, args, *a, **k):
            if _spawns_playconsole(args):
                _refuse(args)
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", Popen)
