"""The image's mem0 patch applies exactly, once, and refuses source it does not recognise."""

import importlib.metadata
from pathlib import Path

import pytest

import apply_mem0_patches as patcher


def _pristine_source() -> str:
    # conftest put a patched copy first on sys.path; read the installed original instead.
    path = Path(importlib.metadata.distribution("mem0ai").locate_file("mem0/memory/main.py"))
    text = path.read_text(encoding="utf-8")
    if patcher.MARKER in text:
        pytest.skip("the installed mem0 is already patched (inside the image)")
    return text


def test_applies_once_and_is_idempotent():
    source = _pristine_source()
    patched = patcher.patch_source(source)
    assert patcher.MARKER in patched
    assert patcher.patch_source(patched) == patched
    compile(patched, "main.py", "exec")


def test_only_the_sync_memory_is_patched():
    patched = patcher.patch_source(_pristine_source())
    async_part = patched[patched.index("class AsyncMemory(MemoryBase):"):]
    assert "goku patch" not in async_part


def test_unknown_source_fails_the_build():
    source = _pristine_source().replace("            top_k=10,\n            filters=search_filters,\n", "", 1)
    with pytest.raises(SystemExit):
        patcher.patch_source(source)


def test_running_patched_code_is_the_patched_copy():
    import mem0.memory.main as m

    assert m.GOKU_PATCH == "mem0-2.2.1-goku-1"
