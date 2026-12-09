"""hermes-bot-fleet provisioning: the one identity step every bot create goes through.

Lives in the box plugin, NOT in the hermes-agent fork, so upstream syncs never touch it (Goku,
2026-10-21). Spec: the bot-creation plan v1, section 4,
with Goku's overrides: no fork module or endpoints, no skills/shared move (the fleet skill is copied
into each new bot's own skills folder), keep the profile on failure (no auto-quarantine), 3 creates
per creator per hour, 20 bots total, hermesvoice out of the scheme, non-Anthropic providers allowed.

Import-time dependencies are stdlib only, so the nightly identity check can import this file with
the system python. Hermes internals (provider registry, model catalog, mem0 _load_config,
upstream config writers) are reached in a subprocess on the Hermes runtime, so an upstream change
breaks one probe loudly instead of the gateway.

Rules kept from the plugin: config.yaml/SOUL/profile.yaml are edited line-targeted and backed up as
<file>.pre-provision-<ts>; messaging channels are never cloned; single-use OAuth grants are never
copied (profiles read the root grant); secrets are never returned.
"""
from __future__ import annotations

import contextlib
import datetime
import difflib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
ROOT = os.path.join(HOME, ".hermes")
PROFILES = os.path.join(ROOT, "profiles")
SOURCE = "hermesbot"
SOURCE_DIR = os.path.join(PROFILES, SOURCE)
AGENT_DIR = os.path.join(ROOT, "hermes-agent")
HERMES = shutil.which("hermes") or os.path.join(HOME, ".local", "bin", "hermes")
VAULT = "/home/ubuntu/vault-write"
AGENTS_DIR = os.path.join(VAULT, "(015) Agents")
SKILLS_AGENTS = os.path.join(AGENTS_DIR, "skills", "agents")
FLEET_SKILL = os.path.join(SKILLS_AGENTS, SOURCE, "hermes-bot-fleet")
BOARD = os.path.join(VAULT, "BOARD.md")
BOARD_LANE = "## Tamamlandı"
LEDGER_DIR = os.path.join(ROOT, "bot-provisioning")
LOCK_PATH = os.path.join(ROOT, "locks", "bot-provision.lock")

NAME_RE = re.compile(r"^[a-z][a-z0-9]{1,23}$")
TITLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$")
RESERVED = {"default", "poke", "hermes", "hermesbot", "root", "shared", "skills", "agents"}
KNOWN_MEM0_IDS = {"poke", "hermes", "hermesbot"}
OUT_OF_SCHEME = {"hermesvoice"}          # voice profile, memory off: never provisioned or configured
MAX_CREATES_PER_HOUR = 3                 # per creator
MAX_CREATES_PER_HOUR_UNKNOWN = 1         # strictest limit when the caller cannot be identified
MAX_BOTS = 20                            # profiles under ~/.hermes/profiles
ROLE_MARK = "<!-- fleet-role -->"
ENV_DROP = ("TELEGRAM_HOME_CHANNEL", "TELEGRAM_HOME_CHANNEL_THREAD_ID")


# ---------------------------------------------------------------- small helpers

def _now() -> float:
    return time.time()


try:  # the owner's local time zone; the box clock is UTC
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("Europe/Istanbul")
except Exception:  # no tzdata: that zone has been UTC+3 all year since 2016
    _TZ = datetime.timezone(datetime.timedelta(hours=3), "+03")


def _local(t=None) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(t or _now(), _TZ)


def _stamp(t=None) -> str:
    return _local(t).strftime("%Y%m%dT%H%M%S")


def _iso(t=None) -> str:
    return _local(t).isoformat(timespec="seconds")


def _date(t=None) -> str:
    return _local(t).strftime("%Y-%m-%d")


def _read(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def _write(path: str, text: str, mode=None) -> None:
    """Atomic write; keeps the old file mode unless one is given."""
    tmp = "%s.tmp-%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(tmp, mode)
    elif os.path.exists(path):
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _backup(path: str, ts: str):
    if not os.path.exists(path):
        return None
    dst = "%s.pre-provision-%s" % (path, ts)
    if not os.path.exists(dst):
        shutil.copy2(path, dst)
    return dst


def _clip(text: str, limit: int = 300) -> str:
    """Cut at a sentence or word boundary, never mid-word."""
    t = " ".join(text.split())
    if len(t) <= limit:
        return t
    cut = t[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    if end >= limit // 2:
        return cut[: end + 1]
    return cut[: cut.rfind(" ")].rstrip(",;:") + "..."


def _clean_env() -> dict:
    """Child env without the caller's profile pins, so `hermes profile create` resolves the real root
    and `hermes -p <name>` runs as <name>, never as the calling bot. INVOCATION_ID/JOURNAL_STREAM are
    dropped too: a chat client started from a systemd unit (gateway, serve, MCP) otherwise passes them to
    the gateway it auto-starts, which then reads as systemd-supervised and never arms its idle exit, so a
    channel-less bot kept an idle gateway forever (scout's, spawned under hermes-mcp.service)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("HERMES_HOME", "HERMES_PROFILE", "HERMES_PROFILE_NAME", "MEM0_AGENT_ID",
                        "INVOCATION_ID", "JOURNAL_STREAM")}
    env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    return env


def _run(args, timeout: int = 240, env=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           env=env if env is not None else _clean_env(), stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ss" % timeout


def _env_values(path: str) -> dict:
    """Parse a .env into key -> value. Internal only: never return these values to a caller."""
    out = {}
    for line in _read(path).split("\n"):
        m = re.match(r"^(?:export\s+)?([A-Za-z0-9_]+)=(.*)$", line)
        if m:
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            out[m.group(1)] = v
    return out


def _home_to_profile(home):
    """Profile name for a Hermes home path: the root is 'default', <root>/profiles/<n> is n, else None."""
    if not home:
        return None
    h = os.path.realpath(str(home))
    if h == os.path.realpath(ROOT):
        return "default"
    if os.path.dirname(h) == os.path.realpath(PROFILES):
        return os.path.basename(h)
    return None


def _session_home():
    """The Hermes home of the CURRENT session: the context-local override that multi-profile hosting
    (hermes serve) binds per turn, else the process HERMES_HOME (a dedicated per-profile gateway)."""
    try:
        from hermes_constants import get_hermes_home_override
        override = get_hermes_home_override()
        if override:
            return str(override)
    except Exception:
        pass
    return os.environ.get("HERMES_HOME", "").strip() or None


def _plugin_owner():
    """The profile whose plugins/ holds this file (every profile loads its own copy)."""
    plugin_dir = os.path.dirname(os.path.abspath(__file__))  # <home>/plugins/hermes-bot-fleet
    return _home_to_profile(os.path.dirname(os.path.dirname(plugin_dir)))


def caller_identity() -> dict:
    """Who is calling: the session's home, cross-checked with the plugin copy's owner. Never the
    process HERMES_PROFILE (hermes serve on 9130 has none, so that read as 'unknown' or as the
    launch profile). A disagreement or no answer is 'unknown'."""
    session = _home_to_profile(_session_home())
    owner = _plugin_owner()
    if session and owner and session != owner:
        return {"caller": None, "session": session, "plugin_owner": owner,
                "detail": "session home %s disagrees with plugin owner %s" % (session, owner)}
    who = session or owner
    return {"caller": who, "session": session, "plugin_owner": owner,
            "detail": "session home" if session else ("plugin owner" if owner else "undetermined")}


def _caller() -> str:
    return caller_identity()["caller"] or "unknown"


def _profile_dirs():
    rows = [("default", ROOT)]
    try:
        names = sorted(os.listdir(PROFILES))
    except OSError:
        names = []
    for n in names:
        p = os.path.join(PROFILES, n)
        if not n.startswith(".") and os.path.isdir(p) and os.path.exists(os.path.join(p, "config.yaml")):
            rows.append((n, p))
    return rows


def _top_block(lines, key):
    """(start, end) line range of a top-level YAML key's body, or (None, None)."""
    start = next((i for i, l in enumerate(lines) if re.match(r"^%s:" % re.escape(key), l)), None)
    if start is None:
        return None, None
    end = start + 1
    while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
        end += 1
    return start, end


def _model_block(cfg_text: str) -> dict:
    lines = cfg_text.split("\n")
    start, end = _top_block(lines, "model")
    vals = {}
    if start is not None:
        for l in lines[start + 1:end]:
            m = re.match(r"^  ([a-z_]+):\s*(.*?)\s*$", l)
            if m:
                vals[m.group(1)] = m.group(2).strip("'\"")
    return vals


def profile_model(pdir: str):
    v = _model_block(_read(os.path.join(pdir, "config.yaml")))
    return v.get("provider", ""), v.get("default", "")


# ---------------------------------------------------------------- identity (sections 3, 4.5, 4.7)

def _memory_enabled(pdir: str) -> bool:
    lines = _read(os.path.join(pdir, "config.yaml")).split("\n")
    s, e = _top_block(lines, "memory")
    if s is None:
        return True
    return not any(re.match(r"^\s+memory_enabled:\s*false\b", l) for l in lines[s + 1:e])


def identity(pdir: str) -> dict:
    """Effective mem0 agent_id: mem0.json agent_id, else .env MEM0_AGENT_ID, else poke (mem0-goku)."""
    js = None
    try:
        with open(os.path.join(pdir, "mem0.json"), encoding="utf-8") as f:
            js = (json.load(f) or {}).get("agent_id") or None
    except (OSError, ValueError):
        pass
    env = _env_values(os.path.join(pdir, ".env"))
    ev = env.get("MEM0_AGENT_ID") or None
    return {"memory_enabled": _memory_enabled(pdir), "mem0_json": js, "env": ev,
            "effective": js or ev or "poke", "hermes_profile": env.get("HERMES_PROFILE"),
            "hermes_home": env.get("HERMES_HOME")}


def identity_flags() -> list:
    """Section 4.7, read-only: poke fallback, mem0.json/.env mismatch, shared effective ids."""
    flags, seen = [], {}
    for name, pdir in _profile_dirs():
        ident = identity(pdir)
        if not ident["memory_enabled"]:
            continue
        eff = ident["effective"]
        if name != "default" and eff == "poke":
            src = "mem0.json" if ident["mem0_json"] else (".env fallback" if ident["env"] else "plugin default")
            flags.append("%s: effective mem0 agent_id is poke (%s)" % (name, src))
        if ident["mem0_json"] and ident["env"] and ident["mem0_json"] != ident["env"]:
            flags.append("%s: mem0.json agent_id %s but .env MEM0_AGENT_ID %s" % (name, ident["mem0_json"], ident["env"]))
        seen.setdefault(eff, []).append(name)
    for eff, names in sorted(seen.items()):
        others = [n for n in names if not (eff == "poke" and n == "default")]  # default owns poke
        if len(names) > 1 and len(others) > 1:
            flags.append("shared mem0 agent_id %s: %s" % (eff, ", ".join(others)))
    return flags


MEM0_LIST_CAP = 20  # the server's list call returns at most 20 rows and ignores limit/page/offset


def mem0_rows_label(n: int):
    """The row count as reported: an exact int below the server's cap, else the string '20+'."""
    return "%d+" % MEM0_LIST_CAP if n >= MEM0_LIST_CAP else n


def mem0_rows(agent_id: str) -> int:
    """One read-only list call with hermesbot's mem0 settings: rows for user_id/agent_id. The server has
    no paging (limit, page_size, page, offset and top_k were all ignored, 2026-10-22), so a result of
    MEM0_LIST_CAP means 'at least that many'; report it with mem0_rows_label()."""
    with open(os.path.join(SOURCE_DIR, "mem0.json"), encoding="utf-8") as f:
        c = json.load(f)
    host = (c.get("host") or c.get("base_url") or "").rstrip("/")
    if not host:
        raise RuntimeError("hermesbot mem0.json has no host")
    q = urllib.parse.urlencode({"user_id": c.get("user_id") or "goku", "agent_id": agent_id})
    req = urllib.request.Request(host + "/memories?" + q,
                                 headers={"X-API-Key": c.get("api_key", ""), "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    rows = d if isinstance(d, list) else (d.get("results") or [])
    return len(rows)


# ---------------------------------------------------------------- Hermes runtime probes (subprocess)

_RUNTIME_PY = None
_BOOT = ("import os, sys, json; os.environ.pop('PYTHONHOME', None); os.environ.pop('PYTHONPATH', None); "
         "sys.path.insert(0, %r); sys._hermes_pin_default_home = True; import hermes_bootstrap\n" % AGENT_DIR)


def _runtime_python() -> str:
    global _RUNTIME_PY
    if not _RUNTIME_PY:
        rc, out = _run([HERMES, "--print-runtime-command"], timeout=60)
        try:
            _RUNTIME_PY = json.loads(out.strip().splitlines()[-1])[0]
        except Exception:
            _RUNTIME_PY = sys.executable
    return _RUNTIME_PY


def _probe(code: str, home: str, timeout: int = 90, extra_env=None) -> dict:
    env = _clean_env()
    env["HERMES_HOME"] = home
    env.update(extra_env or {})
    rc, out = _run([_runtime_python(), "-I", "-c", _BOOT + code], timeout=timeout, env=env)
    for line in reversed(out.strip().splitlines()):
        if line.startswith("@@"):
            return json.loads(line[2:])
    raise RuntimeError("probe failed rc=%s: %s" % (rc, out.strip()[-300:]))


_CATALOG_CODE = """
res = {}
p = os.environ.get('BP_PROVIDER', '')
model = os.environ.get('BP_MODEL', '')
from hermes_cli.models import normalize_provider
canon = normalize_provider(p)
known = set()
try:
    from hermes_cli.auth import PROVIDER_REGISTRY
    known |= set(PROVIDER_REGISTRY)
    pc = PROVIDER_REGISTRY.get(canon)
    res['auth_type'] = getattr(pc, 'auth_type', None)
    res['key_envs'] = list(getattr(pc, 'api_key_env_vars', ()) or ())
except Exception as e:
    res['registry_error'] = str(e)[:200]
try:
    from hermes_cli.models_catalog_static import CANONICAL_PROVIDERS
    known |= {getattr(r, 'id', None) or r[0] for r in CANONICAL_PROVIDERS}
except Exception:
    pass
res['canonical'] = canon
res['known'] = canon in known
try:
    from hermes_cli.models import provider_model_ids
    res['models'] = list(provider_model_ids(canon) or []) if res['known'] else []
except Exception as e:
    res['models'] = []
    res['catalog_error'] = str(e)[:200]
if model and res['known']:
    try:
        from hermes_cli.model_selection_guards import combined_selection_warning
        w = combined_selection_warning(model, provider=canon)
        res['guard_warning'] = getattr(w, 'message', None)
    except Exception:
        res['guard_warning'] = None
print('@@' + json.dumps(res))
"""

_MEM0_LOAD_CODE = """
import importlib.util
spec = importlib.util.spec_from_file_location('bp_mem0_goku', os.environ['BP_MEM0_PLUGIN'])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
print('@@' + json.dumps({'agent_id': m._load_config().get('agent_id')}))
"""

_CFG_SECTIONS_CODE = """
params = json.loads(os.environ['BP_PARAMS'])
applied = {}
from hermes_cli.config import load_config, save_config
def names(v):
    return {str(s).strip() for s in v if str(s).strip()}
cfg = load_config() or {}
if isinstance(params.get('disabled_skills'), list):
    from hermes_cli.skills_config import save_disabled_skills
    save_disabled_skills(cfg, names(params['disabled_skills']))
    applied['skills'] = sorted(names(params['disabled_skills']))
    cfg = load_config() or {}
if isinstance(params.get('enabled_toolsets'), list):
    from hermes_cli.tools_config import _save_platform_tools
    wanted = names(params['enabled_toolsets'])
    kp = cfg.get('known_plugin_toolsets')
    prev_known = kp.get('cli') if isinstance(kp, dict) else None
    if wanted:
        _save_platform_tools(cfg, 'cli', wanted)
    elif isinstance(cfg.get('platform_toolsets'), dict):
        cfg['platform_toolsets'].pop('cli', None)
    # This subprocess has not loaded the profile's plugins, so _save_platform_tools would record the
    # wrong known_plugin_toolsets.cli; keep the profile's own record.
    if prev_known is not None and isinstance(cfg.get('known_plugin_toolsets'), dict):
        cfg['known_plugin_toolsets']['cli'] = prev_known
    save_config(cfg)
    applied['toolsets'] = sorted(wanted)
    cfg = load_config() or {}
if isinstance(params.get('enabled_mcp_servers'), list):
    import yaml
    with open(os.environ['BP_SOURCE_CONFIG'], encoding='utf-8') as f:
        launch_mcp = (yaml.safe_load(f) or {}).get('mcp_servers') or {}
    wanted = names(params['enabled_mcp_servers'])
    mcp = cfg.get('mcp_servers') if isinstance(cfg.get('mcp_servers'), dict) else {}
    for srv in wanted:
        if not isinstance(mcp.get(srv), dict) and isinstance(launch_mcp.get(srv), dict):
            mcp[srv] = dict(launch_mcp[srv])
    for srv, entry in mcp.items():
        if isinstance(entry, dict):
            entry['enabled'] = srv in wanted
            entry.pop('disabled', None)
    if mcp:
        cfg['mcp_servers'] = mcp
    save_config(cfg)
    applied['mcp_servers'] = sorted(s for s in wanted if s in mcp)
print('@@' + json.dumps(applied))
"""


def _has_credential(info: dict):
    """True/False for API-key providers (key present in hermesbot or root .env); None for OAuth/registry-less
    providers, which read the root grant. Only a boolean leaves this function."""
    envs = info.get("key_envs") or []
    if not envs:
        return None
    for path in (os.path.join(SOURCE_DIR, ".env"), os.path.join(ROOT, ".env")):
        vals = _env_values(path)
        if any(vals.get(k) for k in envs):
            return True
    return False


def resolve_model(model: str = "", provider: str = "", base_dir: str = SOURCE_DIR) -> dict:
    """Step 4. Empty model+provider = base_dir's model block (hermesbot's for a create), read at call time.
    Validates the provider against Hermes' registry and the model against the provider catalog."""
    bp, bm = profile_model(base_dir)
    model, provider = (model or "").strip(), (provider or "").strip().lower()
    pre_info = None
    if "/" in model:  # combined 'provider/model' form, e.g. opencode-go/deepseek-v4.1-flash
        head, rest = model.split("/", 1)
        if provider and head.lower() == provider:
            model = rest
        elif not provider and rest:
            try:
                probe = _probe(_CATALOG_CODE, SOURCE_DIR, extra_env={"BP_PROVIDER": head.lower(), "BP_MODEL": rest})
            except Exception:
                probe = {}
            if probe.get("known"):
                provider, model, pre_info = head.lower(), rest, probe
    who = os.path.basename(base_dir.rstrip("/")) if base_dir != ROOT else "default"
    if not model and not provider:
        provider, model, origin = bp, bm, "%s model block" % who
    elif not provider:
        provider, origin = bp, "input (provider from %s)" % who
    elif not model:
        if provider != bp:
            return {"ok": False, "detail": "model is required when provider %s differs from %s's (%s)" % (provider, who, bp)}
        model, origin = bm, "input (model from %s)" % who
    else:
        origin = "input"
    if not (model and provider):
        return {"ok": False, "detail": "%s has no model block to default to" % who}
    warnings = []
    try:
        info = pre_info or _probe(_CATALOG_CODE, SOURCE_DIR, extra_env={"BP_PROVIDER": provider, "BP_MODEL": model})
    except Exception as e:
        info = {"known": None, "models": []}
        warnings.append("catalog probe failed (%s); model not validated" % str(e)[:160])
    if info.get("known") is False:
        return {"ok": False, "detail": "unknown provider %r" % provider}
    canon = info.get("canonical") or provider
    models = info.get("models") or []
    if models and model not in models:
        return {"ok": False, "detail": "model %r is not in the %s catalog" % (model, canon),
                "suggestions": difflib.get_close_matches(model, models, n=5, cutoff=0.3) or models[:10]}
    if not models and info.get("known"):
        warnings.append("%s catalog is empty or unreachable; model not validated" % canon)
    cred = _has_credential(info)
    if cred is False:
        return {"ok": False, "detail": "no %s credential in hermesbot or root .env (needs one of %s)"
                % (canon, ", ".join(info.get("key_envs") or []))}
    guard = info.get("guard_warning")
    if not guard and "contributor" in model.lower():
        guard = ("%s is a contributor model: prompts and outputs may be used by the provider (data policy). "
                 "Confirm with the owner first." % model)
    return {"ok": True, "provider": canon, "model": model, "origin": origin,
            "in_catalog": model in models, "catalog_size": len(models),
            "credential": "present" if cred else "root grant (oauth)",
            "guard_warning": guard, "confirm_required": bool(guard), "warnings": warnings}


# ---------------------------------------------------------------- ledger and lock

def _ledger_path(name: str) -> str:
    return os.path.join(LEDGER_DIR, name + ".json")


def load_ledger(name: str):
    try:
        with open(_ledger_path(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_ledger(led: dict) -> None:
    os.makedirs(LEDGER_DIR, exist_ok=True)
    _write(_ledger_path(led["name"]), json.dumps(led, ensure_ascii=False, indent=2) + "\n", mode=0o600)


def _step(led: dict, step: str, status: str, **extra) -> None:
    led.setdefault("steps", []).append(dict(step=step, status=status, at=_iso(), **extra))
    _save_ledger(led)


@contextlib.contextmanager
def _lock(wait: int = 90):
    """Step 1: exclusive fcntl lock so two surfaces cannot provision at the same time."""
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = _now() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if _now() > deadline:
                    raise TimeoutError("another bot provisioning holds %s" % LOCK_PATH)
                time.sleep(0.5)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _all_ledgers() -> list:
    out = []
    try:
        files = sorted(os.listdir(LEDGER_DIR))
    except OSError:
        return out
    for f in files:
        if f.endswith(".json") and not f.startswith("."):
            led = load_ledger(f[:-5])
            if isinstance(led, dict):
                out.append(led)
    return out


# ---------------------------------------------------------------- validation, clash check, limits

def _readme_owner(folder: str):
    m = re.search(r"Owner:\s*\*\*([^*]+)\*\*", _read(os.path.join(folder, "README.md")))
    return m.group(1).strip() if m else None


def validate(name: str, title: str, role: str, mode: str) -> list:
    errs = []
    if not NAME_RE.match(name):
        errs.append("name must be lowercase letters and digits, start with a letter, 2-24 chars")
    if name in RESERVED:
        errs.append("%s is a reserved name" % name)
    if name in OUT_OF_SCHEME:
        errs.append("%s is a voice profile kept out of bot provisioning" % name)
    if not TITLE_RE.match(title):
        errs.append("title must be letters, digits, space, _ or -, up to 40 chars")
    if mode == "create" and not role.strip():
        errs.append("role is required: one paragraph on what this bot is for and when to ask it")
    if not os.path.isdir(SOURCE_DIR):
        errs.append("source profile hermesbot not found")
    if mode == "create":
        try:
            from hermes_cli.profiles import check_alias_collision  # in-gateway only; skipped elsewhere
            hit = check_alias_collision(name)
            if hit:
                errs.append("alias collision: %s" % hit)
        except ImportError:
            pass
        except Exception as e:
            errs.append("alias check failed: %s" % str(e)[:160])
    return errs


def clash_check(name: str, title: str, mode: str):
    """Section 4.5. Returns (hits, mem0_rows). Every hit is listed so the caller can pick another name in
    the same turn. A new create (mode create) always queries the mem0 server and refuses when it cannot;
    a repair/adopt of the bot's own profile skips the server query, since its own rows are expected."""
    hits = []
    own = mode in ("repair", "adopt")
    for pname, pdir in _profile_dirs():
        ident = identity(pdir)
        eff = ident["effective"] if ident["memory_enabled"] else None
        if pname == name:
            if not own:
                hits.append("profile %s already exists (mem0 agent_id %s)" % (pname, eff or "none, memory off"))
            continue
        if eff == name:
            hits.append("profile %s already uses mem0 agent_id %s%s" % (
                pname, name, " (its rightful owner)" if pname == "default" and name == "poke" else ""))
    if name in KNOWN_MEM0_IDS:
        hits.append("%s is a known mem0 agent_id" % name)
    sk = os.path.join(SKILLS_AGENTS, name)
    if os.path.isdir(sk) and not (own and _readme_owner(sk) == name):
        hits.append("skills folder (015) Agents/skills/agents/%s already exists (owner: %s)" % (name, _readme_owner(sk) or "unknown"))
    wd = os.path.join(AGENTS_DIR, title)
    if os.path.exists(wd) and not (own and _readme_owner(wd) == name):
        hits.append("vault folder (015) Agents/%s already exists (owner: %s)" % (title, _readme_owner(wd) or "unknown"))
    if own:
        return hits, "skipped (repair of the bot's own profile)"
    try:
        rows = mem0_rows(name)
    except Exception as e:
        hits.append("mem0 unreachable: the read-only row check could not run (%s); refusing instead of "
                    "skipping it" % type(e).__name__)
        return hits, "unreachable"
    if rows:
        hits.append("mem0 already has %s rows for agent_id %s" % (mem0_rows_label(rows), name))
    return hits, mem0_rows_label(rows)


def limits(name: str, creator: str) -> list:
    errs = []
    bots = [p for p, _ in _profile_dirs() if p != "default"]
    if len(bots) >= MAX_BOTS:
        errs.append("bot limit reached: %d profiles (max %d)" % (len(bots), MAX_BOTS))
    leds = _all_ledgers()
    recent = sum(1 for l in leds if l.get("created_by") == creator
                 and _now() - float(l.get("created_ts") or 0) < 3600)
    cap = MAX_CREATES_PER_HOUR_UNKNOWN if creator == "unknown" else MAX_CREATES_PER_HOUR
    if recent >= cap:
        errs.append("rate limit: %s already created %d bots in the last hour (max %d)" % (creator, recent, cap))
    parent = next((l.get("created_by") for l in leds if l.get("name") == creator), None)
    if name == creator or (parent and name == parent):
        errs.append("a bot cannot create a bot with its own name or its creator's name")
    return errs


# ---------------------------------------------------------------- edit steps (each one a no-op when already right)

def rebind_env(target: str, name: str) -> dict:
    """Step 6. A cloned .env pins HERMES_HOME/PROFILE and MEM0_AGENT_ID to the SOURCE (hermesbot), so the
    clone would run, and write memory, as the source. Re-pin to the new bot; drop channel routing."""
    path = os.path.join(target, ".env")
    want = {"HERMES_HOME": target, "HERMES_PROFILE": name, "HERMES_PROFILE_NAME": name, "MEM0_AGENT_ID": name}
    old = _read(path)
    done, dropped, out = set(), [], []
    for line in old.split("\n"):
        m = re.match(r"^(export\s+)?([A-Z0-9_]+)=", line)
        if m and m.group(2) in want:
            if m.group(2) not in done:
                out.append("%s%s='%s'" % (m.group(1) or "", m.group(2), want[m.group(2)]))
                done.add(m.group(2))
        elif m and m.group(2) in ENV_DROP:
            dropped.append(m.group(2))
        else:
            out.append(line)
    missing = [k for k in want if k not in done]  # all four pins, not only MEM0_AGENT_ID
    if missing:
        while out and not out[-1].strip():
            out.pop()
        out += ["%s='%s'" % (k, want[k]) for k in missing] + [""]
        done.update(missing)
    new = "\n".join(out)
    if new != old:
        _write(path, new, mode=0o600)
    os.chmod(path, 0o600)
    return {"repinned": sorted(done), "dropped": dropped, "changed": new != old}


def write_mem0(target: str, name: str) -> bool:
    """Step 7 (file part): hermesbot's mem0 connection settings with this bot's agent_id, mode 0600."""
    with open(os.path.join(SOURCE_DIR, "mem0.json"), encoding="utf-8") as f:
        d = json.load(f)
    d["agent_id"] = name
    path = os.path.join(target, "mem0.json")
    new = json.dumps(d, indent=2) + "\n"
    changed = _read(path) != new
    if changed:
        _write(path, new, mode=0o600)
    os.chmod(path, 0o600)
    return changed


def verify_mem0(target: str, name: str) -> dict:
    """Step 7 checks: .env read-back, mem0.json read-back, and mem0-goku's own _load_config() in a
    subprocess with HERMES_HOME=<profile>."""
    env_id = _env_values(os.path.join(target, ".env")).get("MEM0_AGENT_ID")
    js_id = identity(target)["mem0_json"]
    plugin = os.path.join(target, "plugins", "mem0-goku", "__init__.py")
    if not os.path.exists(plugin):
        plugin = os.path.join(SOURCE_DIR, "plugins", "mem0-goku", "__init__.py")
    try:
        loaded = _probe(_MEM0_LOAD_CODE, target, timeout=60,
                        extra_env={"BP_MEM0_PLUGIN": plugin, "MEM0_AGENT_ID": env_id or ""}).get("agent_id")
    except Exception as e:
        loaded = "probe failed: %s" % str(e)[:160]
    return {"env": env_id == name, "mem0_json": js_id == name, "load_config": loaded == name,
            "load_config_value": loaded}


def _set_model_lines(lines: list, provider: str, model: str) -> bool:
    s, e = _top_block(lines, "model")
    if s is None:
        raise ValueError("config.yaml has no top-level model: block")
    cur = {}
    for l in lines[s + 1:e]:
        m = re.match(r"^  (default|provider):\s*(.*?)\s*$", l)
        if m:
            cur[m.group(1)] = m.group(2).strip("'\"")
    switching = cur.get("provider") != provider
    want = {"default": model, "provider": provider}
    body, seen = [], set()
    for l in lines[s + 1:e]:
        m = re.match(r"^  (default|provider|base_url|api_mode|api_key):", l)
        if m and m.group(1) in want:
            body.append("  %s: %s" % (m.group(1), want[m.group(1)]))
            seen.add(m.group(1))
        elif m and switching:
            continue  # the old provider's endpoint must not travel to the new one
        else:
            body.append(l)
    body = ["  %s: %s" % (k, want[k]) for k in ("default", "provider") if k not in seen] + body
    if body == lines[s + 1:e]:
        return False
    lines[s + 1:e] = body
    return True


def _replace_in_block(lines: list, top: str, pattern: str, new: str) -> bool:
    s, e = _top_block(lines, top)
    if s is None:
        return False
    for i in range(s + 1, e):
        if re.match(pattern, lines[i]):
            if lines[i] == new:
                return False
            lines[i] = new
            return True
    return False


def edit_config(target: str, name: str, ts: str, provider=None, model=None, identity_lines: bool = True) -> dict:
    """Step 8. Line-targeted only, never a YAML re-dump. identity_lines=False edits the model block only."""
    path = os.path.join(target, "config.yaml")
    old = _read(path)
    lines = old.split("\n")
    changed = []
    if provider and model and _set_model_lines(lines, provider, model):
        changed.append("model %s/%s" % (provider, model))
    if identity_lines and _replace_in_block(lines, "skills", r"^  create_dir:",
                         "  create_dir: %s" % os.path.join(SKILLS_AGENTS, name)):
        changed.append("skills.create_dir")
    if identity_lines and _replace_in_block(lines, "plugins", r"^        vault_agent_id:", '        vault_agent_id: "%s"' % name):
        changed.append("hermes-bot-fabric vault_agent_id")
    # The clone inherits hermesbot's gateway.standalone: true, which makes the host gateway/serve cron
    # ticker skip the new profile (profiles_to_serve): its routines never fire. Clear it.
    if identity_lines and _replace_in_block(lines, "gateway", r"^  standalone: true\s*$", "  standalone: false"):
        changed.append("gateway.standalone false (host ticker runs its cron)")
    s, e = _top_block(lines, "plugins")
    if identity_lines and s is not None:
        keep = [l for l in lines[s + 1:e] if not re.match(r"^\s+-\s+telegram-bridge\s*$", l)]
        if len(keep) != e - s - 1:
            lines[s + 1:e] = keep
            changed.append("telegram-bridge removed from plugins.enabled")
    backup = None
    if changed:
        backup = _backup(path, ts)
        _write(path, "\n".join(lines))
    return {"changed": changed, "backup": backup}


def set_role(target: str, role: str, ts: str) -> dict:
    """Step 10. Replace everything after the role marker with the role."""
    soul = os.path.join(target, "SOUL.md")
    old = _read(soul)
    new = "%s\n\n%s\n## Role\n\n%s\n" % (old.split(ROLE_MARK)[0].rstrip(), ROLE_MARK, role.strip())
    if new == old:
        return {"changed": False, "backup": None}
    backup = _backup(soul, ts)
    _write(soul, new)
    return {"changed": True, "backup": backup}


def _drop_block(text: str, key: str) -> str:
    out, skip = [], False
    for line in text.split("\n"):
        if re.match(r"^%s:" % re.escape(key), line):
            skip = True
            continue
        if skip and (line.startswith((" ", "\t")) or not line.strip()):
            continue
        skip = False
        out.append(line)
    return "\n".join(out)


def set_profile_meta(target: str, title: str, description: str, created_by: str, ts: str) -> dict:
    """Step 11. Roster entry: description + ui_meta[hermes-bots] (title, automatic blobatar, lineage).
    The clone carries hermesbot's own ui_meta (title 'Hermes Bot'), so the block is replaced whole."""
    path = os.path.join(target, "profile.yaml")
    old = _read(path)
    text = old
    for key in ("description", "description_auto", "ui_meta", "_ui_meta_revisions", "previous_names"):
        text = _drop_block(text, key)
    text = text.rstrip()
    block = ("description: %s\ndescription_auto: false\n"
             "ui_meta:\n  hermes-bots:\n    title: %s\n    custom: true\n    imageKind: shape\n    shape: blobatar\n"
             "    created_by: %s\n    created_at: %s\n_ui_meta_revisions:\n  hermes-bots: 1\n") % (
        json.dumps(description, ensure_ascii=False), json.dumps(title, ensure_ascii=False),
        json.dumps(created_by), json.dumps(_iso()))
    if old and re.search(r"^ui_meta:\n  hermes-bots:\n    title: %s\n" % re.escape(json.dumps(title, ensure_ascii=False)), old, re.M) \
            and "description: %s\n" % json.dumps(description, ensure_ascii=False) in old:
        return {"changed": False, "backup": None}
    backup = _backup(path, ts)
    _write(path, (text + "\n" if text else "") + block)
    return {"changed": True, "backup": backup}


def set_description(target: str, description: str, ts: str) -> dict:
    path = os.path.join(target, "profile.yaml")
    old = _read(path)
    text = _drop_block(_drop_block(old, "description"), "description_auto").lstrip("\n")
    new = "description: %s\ndescription_auto: false\n%s" % (json.dumps(description, ensure_ascii=False), text)
    if new == old:
        return {"changed": False}
    backup = _backup(path, ts)
    _write(path, new)
    return {"changed": True, "backup": backup}


def set_title(target: str, title: str, ts: str) -> dict:
    path = os.path.join(target, "profile.yaml")
    lines = _read(path).split("\n")
    s, e = _top_block(lines, "ui_meta")
    if s is not None:
        for i in range(s + 1, e):
            if lines[i] == "  hermes-bots:":
                j = i + 1
                while j < e and lines[j].startswith("    "):
                    if re.match(r"^    title:", lines[j]):
                        new = "    title: %s" % json.dumps(title, ensure_ascii=False)
                        if lines[j] == new:
                            return {"changed": False}
                        backup = _backup(path, ts)
                        lines[j] = new
                        _write(path, "\n".join(lines))
                        return {"changed": True, "backup": backup}
                    j += 1
    return {"changed": False, "detail": "no ui_meta.hermes-bots.title line to edit"}


# ---------------------------------------------------------------- vault and BOARD (steps 9 and 12)

_SKILLS_README = """# %(name)s skills

Owner: **%(name)s** (Hermes profile `~/.hermes/profiles/%(name)s`).

This is %(name)s's private skill folder (`skills.create_dir` in %(name)s's `config.yaml`). Skills %(name)s creates land here. Shared skills stay in `(015) Agents/skills/shared` (read via `skills.external_dirs`). Other agents don't write here.

`hermes-bot-fleet/` is a copy of hermesbot's fleet skill, so %(name)s can create and configure bots too.

Set up %(date)s by bot provisioning (%(surface)s, created by %(created_by)s).
"""

_WORK_README = """# %(title)s

Owner: **%(name)s** (Hermes profile `~/.hermes/profiles/%(name)s`, cloned from hermesbot).

- Role: %(role)s
- Model: `%(model)s` on `%(provider)s`
- mem0 agent_id: `%(name)s`
- Skills folder: [[(015) Agents/skills/agents/%(name)s/README|skills/agents/%(name)s]]
- Created: %(date)s via %(surface)s by %(created_by)s

This is %(name)s's working-notes folder.

## Tasks
"""


def _write_new(path: str, text: str, written: list) -> None:
    if os.path.exists(path):
        return
    _write(path, text, mode=0o664)
    written.append({"path": path, "sha": _sha(text)})


def _mkdir(path: str, created: list) -> None:
    if not os.path.isdir(path):
        os.makedirs(path)
        created.append(path)


def write_vault(name, title, role, provider, model, created_by, surface, written, created) -> list:
    """Step 9. Files are written only when missing; never overwritten."""
    sub = {"name": name, "title": title, "role": _clip(role, 600), "provider": provider, "model": model,
           "created_by": created_by, "surface": surface, "date": _date()}
    sk = os.path.join(SKILLS_AGENTS, name)
    _mkdir(sk, created)
    _write_new(os.path.join(sk, "README.md"), _SKILLS_README % sub, written)
    fleet = os.path.join(sk, "hermes-bot-fleet")
    if not os.path.exists(fleet) and os.path.isdir(FLEET_SKILL):
        shutil.copytree(FLEET_SKILL, fleet)
        created.append(fleet)
    wd = os.path.join(AGENTS_DIR, title)
    _mkdir(wd, created)
    _write_new(os.path.join(wd, "README.md"), _WORK_README % sub, written)
    return [sk, wd]


def copy_fleet_skill(name: str) -> dict:
    """Give an existing bot the fleet skill in its own skills folder (no skills/shared move)."""
    dst = os.path.join(SKILLS_AGENTS, name, "hermes-bot-fleet")
    if os.path.exists(dst):
        return {"copied": False, "path": dst}
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(FLEET_SKILL, dst)
    return {"copied": True, "path": dst}


def board_card(name, title, surface, created_by) -> str:
    return "- [x] [Oracle] Bot %s created %s (%s, by %s) [[(015) Agents/%s/README|%s]] <!-- bot:%s -->" % (
        name, _date(), surface, created_by, title, name, name)


def add_board_card(name, title, surface, created_by):
    """Step 12. Insert one line at the top of the Tamamlandı lane; never touch other cards."""
    marker = "<!-- bot:%s -->" % name
    text = _read(BOARD)
    if not text:
        raise RuntimeError("BOARD.md not readable")
    if marker in text:
        return None
    lines = text.split("\n")
    lane = next((i for i, l in enumerate(lines) if l.strip() == BOARD_LANE), None)
    if lane is None:
        raise RuntimeError("BOARD.md has no '%s' lane" % BOARD_LANE)
    at = None
    for j in range(lane + 1, len(lines)):
        if lines[j].startswith("## "):
            break
        if lines[j].startswith("- ["):
            at = j
            break
    at = lane + 1 if at is None else at
    card = board_card(name, title, surface, created_by)
    lines.insert(at, card)
    _write(BOARD, "\n".join(lines))
    return card


def remove_board_card(name) -> bool:
    marker = "<!-- bot:%s -->" % name
    text = _read(BOARD)
    if marker not in text:
        return False
    _write(BOARD, "\n".join(l for l in text.split("\n") if marker not in l))
    return True


def undo_vault(name: str, written: list, created: list, card_added: bool) -> list:
    """Rollback (4.6 with Goku's override): undo only this run's vault and BOARD writes; the profile is kept."""
    undone = []
    if card_added and remove_board_card(name):
        undone.append("BOARD card")
    fleet = os.path.join(SKILLS_AGENTS, name, "hermes-bot-fleet")
    if fleet in created:
        shutil.rmtree(fleet, ignore_errors=True)
        undone.append(fleet)
    for w in reversed(written):
        if os.path.exists(w["path"]) and _sha(_read(w["path"])) == w["sha"]:
            os.remove(w["path"])
            undone.append(w["path"])
    for d in reversed(created):
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            undone.append(d)
    return undone


# ---------------------------------------------------------------- verify, first message

def verify(target, name, title, provider=None, model=None) -> dict:
    """Step 13: every value read back from disk."""
    cfg = _read(os.path.join(target, "config.yaml"))
    mv = _model_block(cfg)
    env = _env_values(os.path.join(target, ".env"))
    pins = {"HERMES_HOME": target, "HERMES_PROFILE": name, "HERMES_PROFILE_NAME": name, "MEM0_AGENT_ID": name}
    cd = re.search(r"^  create_dir:\s*(.*?)\s*$", cfg, re.M)
    va = re.search(r'^        vault_agent_id:\s*"?([^"\n]*)"?\s*$', cfg, re.M)
    checks = {
        "model": (mv.get("provider") == provider and mv.get("default") == model) if provider else True,
        "env_pins": all(env.get(k) == v for k, v in pins.items()),
        "env_no_home_channel": not any(k in env for k in ENV_DROP),
        "env_mode_0600": (os.stat(os.path.join(target, ".env")).st_mode & 0o777) == 0o600,
        "mem0_json": identity(target)["mem0_json"] == name,
        "mem0_json_mode_0600": (os.stat(os.path.join(target, "mem0.json")).st_mode & 0o777) == 0o600
        if os.path.exists(os.path.join(target, "mem0.json")) else False,
        "create_dir": bool(cd) and cd.group(1) == os.path.join(SKILLS_AGENTS, name),
        "vault_agent_id": (va.group(1) == name) if va else True,
        "telegram_bridge_off": not re.search(r"^\s+-\s+telegram-bridge\s*$", cfg, re.M),
        "skills_readme": os.path.exists(os.path.join(SKILLS_AGENTS, name, "README.md")),
        "fleet_skill": os.path.exists(os.path.join(SKILLS_AGENTS, name, "hermes-bot-fleet", "SKILL.md")),
        "work_readme": os.path.exists(os.path.join(AGENTS_DIR, title, "README.md")),
        "board_card": ("<!-- bot:%s -->" % name) in _read(BOARD),
    }
    return {"ok": all(checks.values()), "checks": checks,
            "read_back": {"model": mv.get("default"), "provider": mv.get("provider"),
                          "create_dir": cd.group(1) if cd else None, "agent_id": identity(target)["effective"]}}


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_CLI_NOISE = re.compile(r"^\s*(Command helper:|\[[A-Za-z0-9_.-]+\]\s|(DEBUG|INFO|WARNING)\b|hermes: |"
                        r"Resum(ed|ing) session|Session:|Auto-start|Starting gateway|Gateway )", re.I)


def _clean_reply(out: str) -> str:
    """The bot's words only: no ANSI codes, no session_id trailer, no CLI/log lines."""
    text = _ANSI.sub("", out or "")
    text = re.sub(r"\n*session_id:.*$", "", text.strip(), flags=re.S)
    return "\n".join(l for l in text.split("\n") if not _CLI_NOISE.match(l)).strip()


def ping(name: str, prompt: str, tries: int = 3):
    """Step 14 with retry: a just-created profile's first `chat -c "Bot Chat"` can race its gateway
    ("No session found matching 'Bot Chat'"), so try up to 3 times with 5 s / 15 s backoff.
    Returns (rc, reply, session_id, attempts). The reply comes from stdout only."""
    attempts, rc, reply, sid = [], 1, "", None
    for i in range(tries):
        try:
            p = subprocess.run([HERMES, "-p", name, "chat", "-c", "Bot Chat", "--create-if-missing", "-q", prompt, "-Q"],
                               capture_output=True, text=True, timeout=180, env=_clean_env(), stdin=subprocess.DEVNULL)
            rc, out, err = p.returncode, p.stdout or "", p.stderr or ""
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", "timeout after 180s"
        m = re.search(r"session_id:\s*(\S+)", out + "\n" + err)
        sid = m.group(1) if m else sid
        reply = _clean_reply(out) or (_clean_reply(err) if rc == 0 else "")
        tail = _clean_reply(err)[-200:]
        attempts.append({"try": i + 1, "rc": rc, "reply": bool(reply), "error": "" if (rc == 0 and reply) else tail})
        if rc == 0 and reply:
            break
        if i < tries - 1:
            time.sleep(5 * 3 ** i)
    return rc, reply, sid, attempts


# ---------------------------------------------------------------- provision_bot (section 4.3)

FAIL_HOOK_ENV = "HERMES_BOT_PROVISION_FAIL_AFTER"  # Test bot only: force a failure after a named step


def _fail_point(step: str) -> None:
    if os.environ.get(FAIL_HOOK_ENV) == step:
        raise RuntimeError("forced failure after %s (%s test hook)" % (step, FAIL_HOOK_ENV))


def provision_bot(name, role="", title="", model="", provider="", created_by="", surface="chat",
                  intro=None, intro_prompt="", dry_run=False, adopt=False, confirm_expensive_model=False) -> dict:
    """Create (or repair) a bot cloned from hermesbot with its own identity. Returns values read back
    from disk. dry_run runs steps 1-4 (lock, validate + limits, clash check, model) and changes nothing."""
    name = str(name or "").strip().lower()
    role = str(role or "").strip()
    created_by = str(created_by or "").strip() or _caller()
    surface = surface if surface in ("chat", "desktop", "ios", "oracle") else "chat"
    intro = (surface == "chat") if intro is None else bool(intro)
    try:
        with _lock():
            res = _provision_locked(name, role, str(title or "").strip(), str(model or ""), str(provider or ""),
                                    created_by, surface, bool(dry_run), bool(adopt), intro,
                                    bool(confirm_expensive_model))
    except TimeoutError as e:
        return {"ok": False, "stage": "lock", "detail": str(e)}
    if not res.pop("_send_intro", False):
        return res
    # Step 14 runs after the lock is released (a model turn can take minutes); the ledger update that
    # follows is taken under the lock again. Only the call that set intro_pending gets here.
    prompt = intro_prompt or ("You were just created as bot %r. Role: %s\nIn two or three sentences, say who you are, "
                              "what you will do on your own, and what you will not do without being asked." % (name, role))
    rc, reply, sid, attempts = ping(name, prompt)
    ok = rc == 0 and bool(reply)
    # The intro's auto-started gateway idle-exits on its own since fork d572d49da4 (run_idle_exit.py
    # scopes cron homes by _cron_profile_gate); the plugin no longer stops it.
    gw = "left to idle-exit on its own (fork d572d49da4)"
    try:
        with _lock():
            led = load_ledger(name) or {"name": name}
            led["status"] = "provisioned" if ok else "created_intro_failed"
            led["updated_ts"] = _now()
            _step(led, "first_message", "ok" if ok else "failed", rc=rc, session=sid, attempts=attempts)
            _step(led, "intro_gateway", "ok", detail=gw)
    except TimeoutError:
        res.setdefault("warnings", []).append("ledger not updated after the first message: lock timeout")
    res.update({"first_message": reply[:1200], "session_id": sid, "intro_attempts": len(attempts),
                "intro_gateway": gw})
    if not ok:
        res["ok"] = False
        res["detail"] = ("created, but the first message failed after %d tries (%s); the profile was kept at %s. "
                         "Call bot_create again with the same name to retry. Single-use OAuth grants are never "
                         "copied: on a 401 the root grant needs a re-login."
                         % (len(attempts), (attempts[-1].get("error") or "no reply")[:160], res["path"]))
    return res


def _intro_done(led) -> bool:
    return any(s.get("step") == "first_message" and s.get("status") == "ok" for s in (led or {}).get("steps") or [])


def _provision_locked(name, role, title_in, model, provider, created_by, surface, dry_run, adopt,
                      intro=False, confirm_expensive_model=False) -> dict:
    target = os.path.join(PROFILES, name)
    valid_name = bool(NAME_RE.match(name))
    led = load_ledger(name) if valid_name else None
    exists = os.path.isdir(target)
    blocked = None
    if exists and led:
        mode = "repair"
    elif exists and adopt:
        mode = "adopt"
    else:
        mode = "create"
        if exists:
            blocked = "profile %s already exists and was not created by provisioning; pick another name" % name
    if mode == "repair" and led.get("status") == "intro_pending" and _now() - float(led.get("updated_ts") or 0) < 900:
        # The losing side of two parallel creates: the winner is sending the first message right now.
        return {"ok": False, "stage": "concurrent", "path": target,
                "detail": "%s was just created by another call that is sending its first message; nothing was "
                          "changed, check bot_list in a minute" % name}
    title = title_in or (led or {}).get("title") or name.capitalize()

    # Every check runs before any early return, so one answer lists every reason (bug 6).
    errs = validate(name, title, role, mode)
    if blocked:
        errs.insert(0, blocked)
    if mode == "create" and not blocked and valid_name:
        errs += limits(name, created_by)
    hits, mem0_info = clash_check(name, title, mode) if valid_name else ([], "not checked (invalid name)")
    if errs or hits:
        unreachable = mem0_info == "unreachable"
        reasons = errs + (["mem0 unreachable"] if unreachable else [])
        if hits and not errs and len(hits) > (1 if unreachable else 0):
            reasons.append("name clash")
        out = {"ok": False, "stage": "validate" if errs else "clash_check", "detail": "; ".join(reasons)}
        if hits:
            out["clashes"] = hits
        return out
    set_model = mode == "create" or bool(model or provider)
    rm = None
    if set_model:
        rm = resolve_model(model, provider, SOURCE_DIR)
        if not rm.get("ok"):
            rm["stage"] = "resolve_model"
            return rm
        if rm.get("confirm_required") and not confirm_expensive_model:
            return {"ok": False, "stage": "confirm", "confirm_required": True, "dry_run": dry_run,
                    "confirm_message": rm["guard_warning"], "model": rm,
                    "detail": "nothing written; ask the owner, then call again with confirm_expensive_model=true"}
        prov, mdl = rm["provider"], rm["model"]
    else:
        prov, mdl = profile_model(target)
    send_intro = intro and (mode == "create" or not _intro_done(led))

    if dry_run:
        bots = [p for p, _ in _profile_dirs() if p != "default"]
        recent = sum(1 for l in _all_ledgers() if l.get("created_by") == created_by
                     and _now() - float(l.get("created_ts") or 0) < 3600)
        cap = MAX_CREATES_PER_HOUR_UNKNOWN if created_by == "unknown" else MAX_CREATES_PER_HOUR
        return {"ok": True, "dry_run": True, "mode": mode, "name": name, "title": title,
                "caller": caller_identity(),
                "passed": {
                    "lock": LOCK_PATH,
                    "validate": "name rule, reserved names, alias, hermesbot present",
                    "limits": "%d/%d bots, %d/%d creates by %s in the last hour" % (
                        len(bots), MAX_BOTS, recent, cap, created_by) if mode == "create" else "n/a (%s)" % mode,
                    "clash_check": "no profile uses agent_id %s; not a known id; no vault folder" % name,
                    "mem0_rows_on_server": mem0_info,
                    "model": rm},
                "would_do": {
                    "profile": ("%s cloned from %s (channels stripped, no alias, auth shared via root grant)" % (target, SOURCE))
                    if mode == "create" else "%s kept; steps re-checked and fixed in place" % target,
                    "env_pins": {"HERMES_HOME": target, "HERMES_PROFILE": name, "HERMES_PROFILE_NAME": name,
                                 "MEM0_AGENT_ID": name, "dropped": list(ENV_DROP)},
                    "mem0_json_agent_id": name,
                    "config": {"model": "%s/%s" % (prov, mdl), "skills.create_dir": os.path.join(SKILLS_AGENTS, name),
                               "vault_agent_id": name, "telegram-bridge": "removed if enabled"},
                    "vault": [os.path.join(SKILLS_AGENTS, name, "README.md"),
                              os.path.join(SKILLS_AGENTS, name, "hermes-bot-fleet/") + " (copy of hermesbot's)",
                              os.path.join(AGENTS_DIR, title, "README.md")],
                    "soul_role": bool(role), "roster": {"title": title, "avatar": "automatic blobatar", "created_by": created_by},
                    "board_card": board_card(name, title, surface, created_by),
                    "ledger": _ledger_path(name),
                    "first_message": send_intro}}

    ts = _stamp()
    led = led or {}
    led.update({"name": name, "title": title, "source": SOURCE, "status": "in_progress", "updated_ts": _now()})
    led.setdefault("mode", mode)  # the mode that first made the bot; later runs are listed in runs
    led.setdefault("created_by", created_by)
    led.setdefault("surface", surface)
    if mode == "create":
        led["mode"], led["created_by"], led["surface"] = mode, created_by, surface
        led["created_ts"], led["created_at"] = _now(), _iso()
    led.setdefault("runs", []).append({"ts": ts, "mode": mode, "by": created_by})
    first_step = len(led.get("steps") or [])
    _save_ledger(led)
    written, created, card_added = [], [], False
    try:
        if mode == "create":
            rc, out = _run([HERMES, "profile", "create", name, "--clone-from", SOURCE, "--no-alias",
                            "--description", _clip(role, 200)])
            if rc != 0 or not os.path.isdir(target):
                led["status"] = "failed"
                _step(led, "create_profile", "failed", rc=rc)
                return {"ok": False, "stage": "create_profile", "detail": "hermes profile create failed",
                        "output": out[-600:], "ledger": _ledger_path(name)}
            _step(led, "create_profile", "ok")
        _fail_point("create_profile")
        _step(led, "rebind_env", "ok", **rebind_env(target, name))
        changed = write_mem0(target, name)
        vm = verify_mem0(target, name)
        _step(led, "mem0_identity", "ok" if (vm["env"] and vm["mem0_json"] and vm["load_config"]) else "failed",
              mem0_json_written=changed, checks=vm)
        if not (vm["env"] and vm["mem0_json"] and vm["load_config"]):
            raise RuntimeError("mem0 identity check failed: %s" % vm)
        ec = edit_config(target, name, ts, prov if set_model else None, mdl if set_model else None)
        _step(led, "config", "ok", **ec)
        _fail_point("config")
        dirs = write_vault(name, title, role, prov, mdl, led["created_by"], led["surface"], written, created)
        _step(led, "vault", "ok", written=[w["path"] for w in written], created=created)
        _fail_point("vault")
        if role:
            _step(led, "soul_role", "ok", **set_role(target, role, ts))
            _step(led, "roster", "ok", **set_profile_meta(target, title, _clip(role), led["created_by"], ts))
        card = add_board_card(name, title, led["surface"], led["created_by"])
        card_added = card is not None
        _step(led, "board_card", "ok", added=card_added)
        _fail_point("board_card")
        v = verify(target, name, title, prov if set_model else None, mdl if set_model else None)
        _step(led, "verify", "ok" if v["ok"] else "failed", checks=v["checks"])
        if not v["ok"]:
            raise RuntimeError("verify failed: %s" % ", ".join(k for k, ok in v["checks"].items() if not ok))
        led["status"] = "intro_pending" if send_intro else "provisioned"
        led["updated_ts"] = _now()
        _save_ledger(led)
    except Exception as e:
        undone = undo_vault(name, written, created, card_added)
        led["status"] = "failed"
        _step(led, "rollback", "done", error=str(e)[:300], undone=undone, profile_kept=os.path.isdir(target))
        return {"ok": False, "stage": "provision", "path": target, "ledger": _ledger_path(name), "undone": undone,
                "detail": "%s. The profile was kept at %s (no auto-quarantine); call bot_create again with the same "
                          "name to repair it." % (str(e)[:300], target)}
    rb = v["read_back"]
    return {"ok": True, "mode": mode, "name": name, "title": title, "path": target, "provider": rb["provider"],
            "model": rb["model"], "agent_id": rb["agent_id"], "create_dir": rb["create_dir"], "vault_dirs": dirs,
            "board_card": card or "(already on BOARD)", "ledger": _ledger_path(name),
            "steps": ["%s:%s" % (s["step"], s["status"]) for s in led["steps"][first_step:]],
            "warnings": (rm or {}).get("warnings") or [], "_send_intro": send_intro}


# ---------------------------------------------------------------- bot_list / bot_configure (6.6, 6.7)

def list_bots() -> dict:
    rows, ids = [], {}
    for pname, pdir in _profile_dirs():
        ident = identity(pdir)
        cfg = _read(os.path.join(pdir, "config.yaml"))
        mv = _model_block(cfg)
        cd = re.search(r"^  create_dir:\s*(.*?)\s*$", cfg, re.M)
        led = load_ledger(pname) if pname != "default" else None
        cb = (led or {}).get("created_by")
        if not cb:
            m = re.search(r"^    created_by:\s*\"?([^\"\n]+)", _read(os.path.join(pdir, "profile.yaml")), re.M)
            cb = m.group(1) if m else None
        row = {"name": pname, "model": mv.get("default"), "provider": mv.get("provider"),
               "agent_id": ident["effective"] if ident["memory_enabled"] else None,
               "memory": "on" if ident["memory_enabled"] else "off",
               "HERMES_PROFILE": ident["hermes_profile"], "create_dir": cd.group(1) if cd else None,
               "created_by": cb, "provisioned": bool(led), "clash": False}
        rows.append(row)
        if ident["memory_enabled"]:
            ids.setdefault(ident["effective"], []).append(row)
    for eff, group in ids.items():
        for row in group:
            if eff == "poke" and row["name"] == "default":
                continue  # default is poke's rightful owner; the others sharing poke get flagged
            if len(group) > 1 or eff == "poke":
                row["clash"] = True
    rc, out = _run([HERMES, "profile", "list"], timeout=60)
    return {"ok": True, "bots": rows, "gateways": out.strip() if rc == 0 else "profile list failed (rc=%s)" % rc}


def configure_bot(name, caller="", owner_asked=False, role=None, title=None, model=None, provider=None,
                  disabled_skills=None, enabled_toolsets=None, enabled_mcp_servers=None,
                  confirm_expensive_model=False) -> dict:
    """Change a bot after creation. Refuses default, hermesvoice, hermesbot and the calling bot itself
    (hermesbot and itself only with caller hermesbot + owner_asked)."""
    name = str(name or "").strip().lower()
    caller = str(caller or "").strip() or _caller()
    if caller == "unknown":
        return {"ok": False, "detail": "refusing: the calling bot could not be identified (%s); nothing written"
                % caller_identity()["detail"]}
    if name == "default":
        return {"ok": False, "detail": "the root (default) profile is never changed by bot_configure"}
    if name in OUT_OF_SCHEME:
        return {"ok": False, "detail": "%s is a voice profile kept out of bot provisioning" % name}
    if (name == SOURCE or name == caller) and not (caller == SOURCE and owner_asked):
        return {"ok": False, "detail": "a bot cannot reconfigure %s; only hermesbot can, when the owner asked"
                % ("itself" if name == caller else "hermesbot")}
    target = os.path.join(PROFILES, name)
    if not NAME_RE.match(name) or not os.path.isdir(target):
        return {"ok": False, "detail": "no bot named %s" % name}
    try:
        with _lock():
            ts, applied, backups = _stamp(), {}, []
            if model or provider:
                rm = resolve_model(model or "", provider or "", base_dir=target)
                if not rm.get("ok"):
                    return rm
                if rm.get("confirm_required") and not confirm_expensive_model:
                    return {"ok": False, "stage": "confirm", "confirm_required": True,
                            "confirm_message": rm["guard_warning"],
                            "detail": "nothing written; resend with confirm_expensive_model=true once the owner confirms"}
                ec = edit_config(target, name, ts, rm["provider"], rm["model"], identity_lines=False)
                applied["model"] = "%s/%s" % (rm["provider"], rm["model"])
                backups.append(ec["backup"])
            if role:
                r1 = set_role(target, str(role), ts)
                r2 = set_description(target, _clip(str(role)), ts)
                applied["role"] = r1["changed"] or r2["changed"]
                backups += [r1.get("backup"), r2.get("backup")]
            if title:
                if not TITLE_RE.match(str(title)):
                    return {"ok": False, "detail": "title must be letters, digits, space, _ or -, up to 40 chars"}
                t = set_title(target, str(title), ts)
                applied["title"] = t["changed"]
                backups.append(t.get("backup"))
            sections = {k: v for k, v in (("disabled_skills", disabled_skills), ("enabled_toolsets", enabled_toolsets),
                                          ("enabled_mcp_servers", enabled_mcp_servers)) if isinstance(v, list)}
            if sections:
                backups.append(_backup(os.path.join(target, "config.yaml"), ts))
                applied.update(_probe(_CFG_SECTIONS_CODE, target, extra_env={
                    "BP_PARAMS": json.dumps(sections), "BP_SOURCE_CONFIG": os.path.join(SOURCE_DIR, "config.yaml")}))
            led = load_ledger(name)
            if led:
                _step(led, "configure", "ok", by=caller, applied=applied)
    except TimeoutError as e:
        return {"ok": False, "stage": "lock", "detail": str(e)}
    if not applied:
        return {"ok": False, "detail": "nothing to change: pass role, title, model/provider, disabled_skills, enabled_toolsets or enabled_mcp_servers"}
    return {"ok": True, "name": name, "applied": applied, "backups": sorted({b for b in backups if b}),
            "note": "model, toolset and MCP changes load in the bot's next session (or after its serving unit restarts)"}
