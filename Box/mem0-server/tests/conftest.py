"""Test setup: a patched copy of the installed mem0ai, and no network, telemetry or home writes.

The image patches mem0 at build time. Tests run against a temporary copy of the installed package
with the same patch applied, so they exercise exactly the code the image runs. Needs mem0ai 2.2.1
installed (``pip install -r requirements.txt`` without torch is enough; no embedder is loaded).
"""

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="mem0-server-tests-"))
os.environ.setdefault("AUTH_DISABLED", "true")
os.environ.setdefault("MEM0_TELEMETRY", "false")
os.environ.setdefault("MEM0_DIR", str(_TMP / "mem0-home"))

SERVER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))


def _patched_mem0() -> None:
    if "mem0" in sys.modules:
        raise RuntimeError("mem0 was imported before the test patch was applied")
    spec = importlib.util.find_spec("mem0")
    if spec is None:
        raise RuntimeError("mem0ai is not installed")
    source = Path(list(spec.submodule_search_locations)[0])
    target = _TMP / "site" / "mem0"
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    sys.path.insert(0, str(target.parent))
    sys.path.insert(0, str(SERVER_DIR / "patches"))
    import apply_mem0_patches

    main_py = target / "memory" / "main.py"
    main_py.write_text(apply_mem0_patches.patch_source(main_py.read_text(encoding="utf-8")), encoding="utf-8")


_patched_mem0()
