"""Share dependency-light bootstrap, text, JSON and guarded-opener contracts."""
from __future__ import annotations

import errno
import hashlib
import html
import json
import os
import re
import shutil
import stat
import sys
import time
import unicodedata
import urllib.request
import uuid
from contextlib import suppress

import error_codes
# Preserve the public helpers here for existing callers. Pure consumers use mcs_values directly.
from mcs_values import (
    _finite_json_float,
    canonical as canonical,
    loads_dict as loads_dict,
    payload_hash as payload_hash,
    positive as positive,
    reject_constant as reject_constant,
    strict_json as strict_json,
    text_sha256 as text_sha256,
    unique_pairs as unique_pairs,
    valid_hash as valid_hash,
    valid_text as valid_text,
)
from safe_io import read_private_bytes, read_regular_nofollow


# Analysis consumers share this vocabulary. Only logging needs every domain's codes.
KNOWN_ERROR_CODES = error_codes.SHARED_ERROR_CODES
HOME = os.path.abspath(os.path.expanduser(os.environ.get("MCS_ROOT", "~/.mcs")))
# checkout root; scripts/mcs_upgrade.py runs a target tag's code from a
# temp dir and points it at the live checkout through MCS_UPDATE_REPO
REPO = os.path.abspath(os.environ.get("MCS_UPDATE_REPO") or os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CONF_PATH = os.path.join(HOME, "config.json")
DB = os.path.join(HOME, "data", "ledger.db")
ATTACH_DIR = os.path.join(HOME, "data", "attachments")
# written under <HOME>/data by mcs_update while an update is applied
CACHE = os.path.join(HOME, "token_cache.json")   # outside data/ (sandbox-mounted)
CHROME_PROFILE = os.path.join(HOME, "chrome-profile")
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


CONFIG_MAX_BYTES = 1024 * 1024
DOTENV_MAX_BYTES = 64 * 1024
_weak_warned: set = set()
_env_unusable_warned: set = set()


def _read_local(path: str, limit: int) -> bytes:
    """Bounded no-follow read of a regular local file; group/world-writable
    or foreign-owned files are read but warned once per path (warn-only
    this release so an update cannot brick an install with loose modes)."""
    raw = read_regular_nofollow(path, limit, ValueError)
    if len(raw) > limit:
        raise ValueError
    # shortcut: lstat after the read can race a swap; it only gates a warning
    with suppress(OSError):
        st = os.lstat(path)
        if (st.st_mode & 0o022 or st.st_uid != os.getuid()) \
                and path not in _weak_warned:
            _weak_warned.add(path)
            print(f"mcs: local_file_permissions_weak ({os.path.basename(path)})",
                  file=sys.stderr)
    return raw


def _scan_provider_names(data_fd, fixed_names, *, stop_at_remnant):
    """Keep a fixed name even if it disappears before stat. Preserve later scan errors."""
    present = False
    with os.scandir(data_fd) as entries:
        for index, entry in enumerate(entries):
            if index >= 100000:
                raise ValueError("provider_artifact_scan_limit")
            name = entry.name
            if name.startswith((".provider-settings-backup-", ".provider-settings-stage-")):
                if stop_at_remnant:
                    return True
                present = True
            elif name in fixed_names:
                present = True
    return present


def _provider_artifact_present(data_fd, fixed_names=()):
    """Stop at the first backup or stage entry as in the original migration probe."""
    return _scan_provider_names(data_fd, fixed_names, stop_at_remnant=True)


def _provider_fixed_present(fd, names):
    for name in names:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return True
    return False


def _provider_body_conflict(path, expected):
    # None is an observed absence. Without a sample, retain the original inline probe.
    if expected is ...:
        try:
            document = parse_config(_read_local(path, CONFIG_MAX_BYTES))
        except (OSError, ValueError, RecursionError):
            return False
        return isinstance(document, dict) and "provider_settings" in document
    try:
        return _read_local(path, CONFIG_MAX_BYTES) != expected
    except FileNotFoundError:
        return expected is not None


def _provider_config_active(path):
    """Probe for verified settings without taking a legacy read snapshot."""
    return _check_provider_config(path, final=False)


def _check_provider_config(path, *, final, expected=...):
    absolute = os.path.abspath(path)
    if os.path.basename(absolute) != "config.json":
        return False
    # A link followed by ".." can reach a different parent than abspath().
    # Compare an observed body and its adjacent data/ using the actual input.
    if expected is ...:
        path = absolute
    data = os.path.join(os.path.dirname(path), "data")
    fixed = (".provider-settings-authority.json", ".provider-settings-pending.json", "provider_settings")
    for name in fixed:
        try:
            os.lstat(os.path.join(data, name))
        except FileNotFoundError:
            continue
        except OSError as error:
            # Even a short relative link/.. can expand past the limit with a marker.
            # normpath preserves leading "..". Use the spelling only to select the
            # fd-relative checks below, and open data/ through the original input.
            if error.errno == errno.ENAMETOOLONG and (
                    data != os.path.normpath(data) or os.pardir in data.split(os.sep)):
                break
            raise ProviderSettingsUnreadable("provider_settings_unreadable") from error
        return True

    def identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid)

    def check_directory(fd, before):
        after = os.fstat(fd)
        current = os.stat(data, follow_symlinks=False)
        if not identity(before) == identity(after) == identity(current):
            raise ValueError("provider_settings_changed")
        return not (before.st_mtime_ns == after.st_mtime_ns == current.st_mtime_ns
                    and before.st_ctime_ns == after.st_ctime_ns == current.st_ctime_ns)

    retry_identity = None
    for attempt in range(2):
        try:
            try:
                fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            except FileNotFoundError:
                if retry_identity is not None:
                    raise ValueError("provider_settings_changed") from None
                if os.path.lexists(data):
                    raise ValueError("provider_settings_unreadable") from None
                present = _provider_body_conflict(path, expected)
                if present or not final:
                    return present
                try:
                    os.lstat(data)
                except FileNotFoundError:
                    return False
                raise ValueError("provider_settings_changed")
            try:
                before = os.fstat(fd)
                if retry_identity is not None and identity(before) != retry_identity:
                    raise ValueError("provider_settings_changed")
                present = _provider_artifact_present(fd, fixed) if final else _provider_artifact_present(fd)
                present = _provider_fixed_present(fd, fixed) or present
                times_changed = check_directory(fd, before)
                # Runtime writes move the directory times. Retry once, but
                # never discard positive evidence while confirming a legacy read.
                if not attempt and times_changed and not (final and present):
                    retry_identity = identity(before)
                    continue
                if present or _provider_body_conflict(path, expected):
                    return True
                if not final:
                    return False
                # A rollback can remove all traces of a transient body or gap.
                # We checked pending between samples. Check names again on this
                # same fd, with pending before authority to catch a completed save.
                present = _scan_provider_names(fd, fixed, stop_at_remnant=False)
                authority, pending, providers = fixed
                present = _provider_fixed_present(fd, (pending, authority, providers)) or present
                check_directory(fd, before)
                return present
            finally:
                os.close(fd)
        except (OSError, ValueError) as error:
            raise ProviderSettingsUnreadable("provider_settings_unreadable") from error


class ConfigConflict(ValueError):
    """Another configuration writer owns or changed this edit's base."""


class ProviderSettingsUnreadable(RuntimeError):
    """Provider settings cannot be read consistently and must not default open."""


# Read failures that can occur inside a commit's write window: bounded retry
# absorbs the blip; anything else (or a persistent failure) stays fail-closed.
_TRANSIENT_PROVIDER_READ = frozenset({
    "provider_settings_changed", "provider_settings_pending",
    "provider_file_changed", "provider_file_missing", "provider_snapshot_changed"})


def provider_read_interrupted(error) -> bool:
    """Positive evidence of a pending save or change during a read. A missing file alone is insufficient."""
    if isinstance(error, ProviderSettingsUnreadable) and error.__cause__ is not None:
        error = error.__cause__
    if not isinstance(error, (ValueError, ProviderSettingsUnreadable)):
        return False
    reason = str(error)
    return reason in _TRANSIENT_PROVIDER_READ and reason != "provider_file_missing"


def _paid_routes_closed(common: dict) -> dict:
    """Common settings with every provider-owned paid route closed."""
    # The mark lets guards hold (not discard) work: this "off" is synthesized, not the owner's.
    cfg = {**common, "provider_unavailable": True}
    cloud = cfg.get("cloud_llm", {})
    semantic = cfg.get("semantic", {})
    if isinstance(cloud, dict):
        cfg["cloud_llm"] = {**cloud, "mode": "off"}
    if isinstance(semantic, dict):
        cfg["semantic"] = {**semantic, "daily_request_budget": 0}
    return cfg


def alert_only_config(path: str = CONF_PATH) -> dict:
    """Unverified common settings for monitoring alerts while provider settings are unreadable.

    The watcher must still name the fault and reach the system channel; paid
    routes stay closed and callers must not act on this view otherwise."""
    try:
        raw = parse_config(_read_local(path, CONFIG_MAX_BYTES))
    except (OSError, ValueError, TypeError, RecursionError):
        return {}
    return _paid_routes_closed(raw) if isinstance(raw, dict) else {}


def _load_config(path, *, allow_provider_unavailable=False, provider=None, wait=True):
    """Apply the same installation check to ordinary and provider-specific configuration views."""
    import mcs_tenant

    root = os.path.dirname(os.path.abspath(path))
    try:
        try:
            cfg = _config_view(path, allow_provider_unavailable=allow_provider_unavailable,
                               provider=provider, wait=wait)
        except FileNotFoundError:
            if os.path.basename(path) == "config.json" and mcs_tenant.binding_required(root):
                raise ProviderSettingsUnreadable("tenant_configuration_missing") from None
            raise
        except (OSError, ValueError, TypeError, RecursionError):
            if os.path.basename(path) == "config.json" and mcs_tenant.binding_required(root):
                raise ProviderSettingsUnreadable("tenant_configuration_unreadable") from None
            raise
        if os.path.basename(path) == "config.json":
            mcs_tenant.validate_config(root, cfg)
        return cfg
    except mcs_tenant.TenantError:
        # load_config normally falls back to defaults after a ValueError. A
        # changed identity must not become a new installation with defaults.
        raise ProviderSettingsUnreadable("tenant_configuration_mismatch") from None


def _config_view(path, *, allow_provider_unavailable=False, provider=None, wait=True):
    active = _provider_config_active(path)
    if active:
        try:
            import provider_config_loader

            return provider_config_loader.load_provider_config(
                path,
                allow_provider_unavailable=allow_provider_unavailable,
                provider=provider,
                wait=wait,
                transient_errors=_TRANSIENT_PROVIDER_READ,
                paid_routes_closed=_paid_routes_closed,
                sleep=time.sleep,
            )
        except (OSError, ValueError, TypeError, RecursionError) as error:
            raise ProviderSettingsUnreadable("provider_settings_unreadable") from error
    observed = ...
    try:
        try:
            observed = _read_local(path, CONFIG_MAX_BYTES)
        except FileNotFoundError:
            observed = None
            raise
        raw = parse_config(observed)
    finally:
        # With link/.. the normalized parent can differ. Retain its original
        # veto as well, without comparing two different files' contents.
        also_normalized = observed is not ... and os.pardir in os.fsdecode(path).split(os.sep)
        if (_check_provider_config(path, final=True, expected=observed)
                or (also_normalized and _check_provider_config(path, final=True))):
            raise ProviderSettingsUnreadable("provider_settings_changed")
    if isinstance(raw, dict) and "provider_settings" in raw:
        # The initial probe may have read a different file through link/..
        # so the inline key alone is no evidence of an interrupted save.
        if not also_normalized and os.path.basename(os.path.abspath(path)) == "config.json":
            raise ProviderSettingsUnreadable("provider_settings_changed")
        raise ProviderSettingsUnreadable("provider_authority_missing")
    return raw if isinstance(raw, dict) else None


def load_config_checked(path: str = CONF_PATH, *, missing_ok: bool = False,
                        provider: str | None = None, wait: bool = True) -> dict | None:
    """Return validated composite settings, or None when a consistent read fails.

    ``provider`` selects the model and profiles used to compose verified
    settings in either layout. Legacy config.json is returned unchanged
    after its contents and the absence of provider settings are rechecked.
    Without ``wait`` a provider-settings update in progress reads as a failure
    at once instead of being waited out."""
    try:
        return _load_config(path, provider=provider, wait=wait)
    except FileNotFoundError:
        return {} if missing_ok else None
    except (ProviderSettingsUnreadable, OSError, ValueError, TypeError, RecursionError):
        return None


class UnreadableConfig(dict):
    """The empty defaults standing for a config.json that exists but cannot be read, so a caller can
    tell "nothing is configured" from "the settings are unknown" in the same single read."""


def config_read_state(path: str = CONF_PATH) -> tuple[dict, str]:
    """The settings ``load_config`` reads, with whether they were "read", or are defaults
    because the file is "missing" or "unreadable" (malformed, unreadable provider settings)."""
    try:
        config = _load_config(path, allow_provider_unavailable=True)
    except FileNotFoundError:
        return {}, "missing"
    except (ProviderSettingsUnreadable, OSError, ValueError, TypeError, RecursionError):
        return {}, "unreadable"
    return (config, "read") if config is not None else ({}, "unreadable")


def coverage_cfg_fingerprint(cfg) -> str | None:
    """Fingerprint of the inputs outside the snapshot that the patient-context
    coverage computation reads: the settings content and the presence of the
    installation's TypeSafe key (cloud routing depends on it without any
    config.json edit). Returns None when the settings are not serializable."""
    import hashlib
    import json as _json
    try:
        base = _json.dumps(cfg, sort_keys=True, ensure_ascii=False, default=str).encode()
    except (TypeError, ValueError, RecursionError):
        return None
    try:
        key_present = bool(private_env_value("TYPESAFE_API_KEY"))
    except BaseException:
        key_present = False
    return hashlib.sha256(base + b"\x00typesafe-key:" + repr(key_present).encode()).hexdigest()


def load_config(path: str = CONF_PATH) -> dict:
    """config.json -> dict; missing/malformed files fall back to defaults."""
    config = load_config_marked(path)
    return {} if isinstance(config, UnreadableConfig) else config


def load_config_marked(path: str = CONF_PATH) -> dict:
    """``load_config``, with a malformed or unreadable file returned as ``UnreadableConfig`` (empty)
    so the caller can tell it from a missing one; unverifiable provider settings still raise."""
    try:
        config = _load_config(path, allow_provider_unavailable=True)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, RecursionError):
        return UnreadableConfig()
    return config if config is not None else UnreadableConfig()


def config_unreadable() -> bool:
    """Whether the settings file exists but cannot be read, which ``load_config`` hides behind an empty dict."""
    return isinstance(load_config_marked(), UnreadableConfig)


def env_value(key: str, paths=None, check_env: bool = True) -> str | None:
    """KEY=value lookup shared by notify_flush/semantic/semantic_jev.

    Order: process env (unless check_env=False — file-pinned lookups like
    per-profile Discord tokens pass False so a stray shell var can never
    override the profile's own file), then each dotenv file in `paths`.
    Default paths: ~/.mcs/.env then ~/.hermes/.env.
    Secrets must never reach logs/payloads — callers hold that contract."""
    if check_env and os.environ.get(key):
        return os.environ[key]
    for path in (paths if paths is not None else
                 (os.path.join(HOME, ".env"),
                  os.path.expanduser("~/.hermes/.env"))):
        # A dotenv must be a private file (owner-only, regular, bounded):
        # a weak mode/owner or oversized one is never opened for values —
        # warn once per path and fall back like a missing file.
        try:
            raw = read_private_bytes(path, DOTENV_MAX_BYTES)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            if path not in _env_unusable_warned:
                _env_unusable_warned.add(path)
                print(f"mcs: local_file_permissions_weak ({os.path.basename(path)})",
                      file=sys.stderr)
            continue
        # an undecodable (non-UTF-8) dotenv is skipped like an unreadable one
        with suppress(ValueError):
            for line in raw.decode(
                    "utf-8").splitlines(keepends=True):
                if line.startswith(key + "="):
                    v = line.split("=", 1)[1].strip()
                    # decodes lifecycle_io.write_env's quoting; the standalone
                    # credential loader (mcs_standalone.config._env_tokens)
                    # keeps a stricter copy that fails closed on bad JSON
                    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                        if v[0] == '"':
                            try:
                                v = json.loads(v)
                            except ValueError:
                                v = v[1:-1]
                        else:
                            v = v[1:-1]
                    if v:
                        return v
                    # an emptied `KEY=` line is "not configured" — same
                    # as an empty env var, it must not shadow a real
                    # value in a later dotenv file
                    break
    return None


def provider_switches():
    """Installation controls for dispatch only. They do not change the interpretation of saved results."""
    return {
        "TYPESAFE_API_KEY": "MCS_JEV_ENABLED",
        "MCS_ANTHROPIC_API_KEY": "MCS_ANTHROPIC_ENABLED",
        "MCS_OPENAI_API_KEY": "MCS_OPENAI_ENABLED",
    }


def _private_assignments(lines, name, *, strict=False):
    """Include damaged and exported assignments when checking uniqueness."""
    # A BOM is not whitespace to Python. Detect a prefixed assignment as
    # damaged, not an absent opt-out, including when a second line says on.
    assignment = re.compile(r"^[\s\ufeff]*(?:export[\s\ufeff]+)?" + re.escape(name) + r"\b")

    def matches(line):
        if assignment.match(line):
            return True
        if not strict or line.isprintable():
            return False
        # Count hidden names as damaged assignments. Never use a fragment
        # as a value: only the original physical line can grant permission.
        marked = "".join(c if c.isprintable() else "\n" for c in line)
        return any(assignment.match(part) for part in marked.split("\n"))

    return [line for line in lines if matches(line)]


def _send_setting(lines, name, *, require_explicit=False):
    """Existing installations have no switch. Ambiguous or damaged settings never enable sending."""
    entries = _private_assignments(lines, name, strict=require_explicit)
    if not entries:
        return not require_explicit
    if entries == [name + "=on"]:
        return True
    if entries == [name + "=off"]:
        return False
    return None


def _private_env_lookup(key: str, root=None, *, stored=False, require_explicit=False, strict=False) -> tuple:
    """(value, None) or (None, fixed reason code); the code never carries file content."""
    from safe_io import fdopen_owned
    try:
        fd = os.open(os.path.join(root or HOME, ".env"),
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, "env_file_missing"
    except OSError:
        return None, "env_file_unreadable"
    try:
        with fdopen_owned(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None, "env_file_not_regular"
            if st.st_uid != os.getuid():
                return None, "env_file_owner"
            if stat.S_IMODE(st.st_mode) != 0o600:
                return None, "env_file_mode_not_0600"
            if st.st_size > DOTENV_MAX_BYTES:
                return None, "env_file_too_large"
            raw = stream.read(DOTENV_MAX_BYTES + 1)
        if len(raw) > DOTENV_MAX_BYTES:
            return None, "env_file_too_large"
        strict = strict or require_explicit
        text = raw.decode("utf-8")
        # splitlines() also terminates values at VT, bare CR and Unicode
        # separators. Only LF and CRLF can terminate an explicit grant.
        lines = text.replace("\r\n", "\n").split("\n") if strict else text.splitlines()
    except OSError:
        return None, "env_file_unreadable"
    except UnicodeError:
        return None, "env_file_not_utf8"
    # Inspect the switch and its credential in the same read, including for long-running workers.
    switches = provider_switches()
    if key in switches.values():
        enabled = _send_setting(lines, key, require_explicit=require_explicit)
        if enabled is None:
            return None, "provider_switch_invalid"
        return ("on" if enabled else "off"), None
    if require_explicit and (stored or key not in switches):
        return None, "provider_switch_invalid"
    if not stored and key in switches:
        enabled = _send_setting(lines, switches[key], require_explicit=require_explicit)
        if enabled is None:
            return None, "provider_switch_invalid"
        if not enabled and not require_explicit:
            return None, "provider_disabled"
    if strict:
        lines = _private_assignments(lines, key, strict=True)
        if len(lines) > 1:
            return None, "key_duplicate"
        if lines and not lines[0].startswith(key + "="):
            return None, "key_export_prefix" if "export" in lines[0] else "key_whitespace_or_control"
    matches = [line.split("=", 1)[1] for line in lines if line.startswith(key + "=")]
    if not matches:
        exported = any(line.startswith("export " + key + "=") for line in lines)
        return None, "key_export_prefix" if exported else "key_missing"
    if len(matches) != 1:
        return None, "key_duplicate"
    value = matches[0]
    if strict and not value.isprintable():
        return None, "key_whitespace_or_control"
    try:
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            if strict and value[0] == "'" and "'" in value[1:-1]:
                return None, "key_quote_invalid"
            value = json.loads(value) if value[0] == '"' else value[1:-1]
        elif strict and ('"' in value or "'" in value):
            return None, "key_quote_invalid"
    except ValueError:
        return None, "key_quote_invalid"
    if not isinstance(value, str) or not value:
        return None, "key_empty"
    if (strict and not value.isprintable()) or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in value):
        return None, "key_whitespace_or_control"
    # Preserve key-loss diagnostics for an absent credential. A registered
    # key needs a positive grant in this very same snapshot for patient work.
    if require_explicit and not enabled:
        return None, "provider_disabled"
    return value, None


def until_epoch(value) -> float:
    """Epoch seconds of a configured ISO 8601 end time that names its UTC offset."""
    from datetime import datetime
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("until_invalid")
    # Installer helpers on Python 3.9/3.10 reject Z. Other newer ISO forms
    # in older CLI output or manual settings may need resaving with cloud_cli.
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("until_needs_offset")
    return parsed.timestamp()


def private_env_value(key: str, root=None, *, require_explicit=False) -> str | None:
    """Read a provider key from an owner-only regular MCS dotenv, never the environment."""
    return _private_env_lookup(key, root, require_explicit=require_explicit)[0]


def private_env_problem(key: str, root=None, *, stored=False, require_explicit=False) -> str | None:
    """Return a fixed problem code. Setup can inspect registration independently of dispatch."""
    return _private_env_lookup(key, root, stored=stored, require_explicit=require_explicit)[1]


def stored_provider_key_problem(key: str, root=None) -> str | None:
    """Check registration with the dispatch parser, independently of the send switch."""
    if key not in provider_switches():
        return "provider_switch_invalid"
    return _private_env_lookup(key, root, stored=True, strict=True)[1]


def provider_enabled(key: str, root=None, *, require_explicit=False) -> bool | None:
    """The local send switch, independent of key presence, facility approval and spending limits."""
    value, problem = _private_env_lookup(provider_switches()[key], root, require_explicit=require_explicit)
    if problem == "env_file_missing":
        return not require_explicit
    return None if problem else value == "on"


def stopped_provider_matches(key, root, expected):
    """Match a sent request to its original credential without enabling a new send."""
    return (bool(expected) and provider_enabled(key, root) is False
            and _private_env_lookup(key, root, stored=True)[0] == expected)


def saved_provider_key_matches(key, root, expected):
    """Verify storage without making a disabled key available to transport clients."""
    if provider_enabled(key, root) is False:
        return _private_env_lookup(key, root, stored=True)[0] == expected
    return private_env_value(key, root) == expected


# 4xx statuses that mean "try again later", not a permanent refusal
# (408 timeout, 425 too early, 429 rate limit)
RETRY_LATER_4XX = frozenset({408, 425, 429})


def hermes_exe(cfg: dict, path: str | None = None) -> str:
    """The `hermes` binary: config hermes_bin, else PATH (or `path`), else
    the standard user-local install — the launchd PATH is minimal."""
    exe = cfg.get("hermes_bin")
    if isinstance(exe, str) and exe.strip():
        return exe.strip()
    return shutil.which("hermes", os.F_OK | os.X_OK, path) \
        or os.path.expanduser("~/.local/bin/hermes")


def has_sqlite_sidecars(path) -> bool:
    """True when a -wal, -shm or -journal entry (even a dangling symlink)
    sits next to ``path`` — the file is then not a static snapshot."""
    return any(os.path.lexists(f"{path}{suffix}")
               for suffix in ("-wal", "-shm", "-journal"))


def file_sha256(path) -> str:
    """Streaming sha256 of a file — shared by operations/refstats so the
    digest contract (chunks of 64 KiB, hex digest) is defined once."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sql_trim_whitespace() -> str:
    """Second argument to SQLite trim() when matching Python's str.strip()."""
    return (' \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680'
            '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a'
            '\u2028\u2029\u202f\u205f\u3000')


def valid_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def json_object(text: str) -> dict | None:
    """First `{...}` block in LLM output parsed as a dict — models wrap
    JSON in prose, so the JSON object is located, not assumed.
    raw_decode stops at the object's own closing brace; a greedy
    first-{/last-} match would swallow trailing prose braces and fail."""
    return _model_object(text, locate=True)


def json_answer_object(text) -> dict | None:
    """The one JSON object a model was asked to answer with, or None.

    Unlike ``json_object`` the answer is the object opened by the first
    ``{``: when it does not parse, no inner object is salvaged in its place.
    Raw control characters inside strings are read as written (a verbatim
    quote of a source holding TABs); the grammar is otherwise unchanged."""
    return _model_object(text, locate=False)


def _model_object(text, *, locate):
    """Reject ambiguous or unstorable model output before extraction and replay."""
    if not isinstance(text, str):
        return None
    decoder = json.JSONDecoder(strict=locate, object_pairs_hook=unique_pairs,
                               parse_constant=reject_constant, parse_float=_finite_json_float)
    for match in re.finditer(r"\{", text):
        try:
            value, _end = decoder.raw_decode(text, match.start())
            canonical(value)  # Escaped lone surrogates decode but cannot be stored as UTF-8.
        except json.JSONDecodeError:
            if locate:
                continue
            return None
        except (ValueError, RecursionError):
            # Never salvage a nested object after a failed integrity check.
            return None
        return value if isinstance(value, dict) else None
    return None


def parse_config(raw: bytes):
    """The one strict config.json parse every reader shares: a repeated key
    or NaN/Infinity is a ValueError, never a silently kept value."""
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                      parse_constant=reject_constant, parse_float=_finite_json_float)


def safe_error_code(exc) -> str:
    """Error code safe to log: a registered fixed ValueError code, else the type name."""
    # user text/SQL/paths must never be interpolated into error logs —
    # only literals registered in error_codes.KNOWN_ERROR_CODES echo back
    return exc.args[0] if type(exc) is ValueError and len(exc.args) == 1 \
        and type(exc.args[0]) is str and exc.args[0] in error_codes.KNOWN_ERROR_CODES \
        else type(exc).__name__


def html_to_text(h: str) -> str:
    h = re.sub(r"<br\s*/?>", "\n", h or "")
    h = re.sub(r"</(p|div|li)>", "\n", h)
    # An unmatched trailing '<' can never match the original tag pattern.
    # Excluding that suffix avoids retrying the regex from every '<' in it.
    last_close = h.rfind(">")
    prefix, suffix = h[:last_close + 1], h[last_close + 1:]
    return html.unescape(re.sub(r"<[^>]+>", "", prefix) + suffix).strip()


def _combines(ch: str) -> bool:
    norm = unicodedata.normalize("NFKC", ch)
    return bool(norm) and all(unicodedata.combining(c) for c in norm)


def fold_blocks(text: str, size: int):
    """Yield (source offset, text) blocks without splitting a fold_map character cluster."""
    if size < 1:
        raise ValueError("block_size_must_be_positive")
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        while end < len(text) and _combines(text[end]):
            end += 1
        yield start, text[start:end]
        start = end


def fold_map(text: str, casefold: bool = False) -> tuple[str, list, list]:
    """``text`` NFKC-normalized (optionally casefolded) with whitespace
    removed, plus each output char's source span as parallel
    ``starts``/``ends`` code-point lists. A base char and its following
    combining marks (halfwidth ﾞﾟ included) normalize together, so
    ﾊﾞ folds to バ; NFKC may expand one source into several chars, all
    mapped to that source."""
    out, starts, ends = [], [], []
    i, n = 0, len(text)
    while i < n:
        j = i + 1
        while j < n and _combines(text[j]):
            j += 1
        norm = unicodedata.normalize("NFKC", text[i:j])
        for c in norm.casefold() if casefold else norm:
            if not c.isspace():
                out.append(c)
                starts.append(i)
                ends.append(j)
        i = j
    return "".join(out), starts, ends


def fold_find(text: str, term: str, casefold: bool = False) -> tuple[int, int] | None:
    """The UNIQUE original span of ``term`` in ``text`` compared after
    ``fold_map``, or None when absent, ambiguous, or starting/ending
    inside one source's expansion (never a partial char)."""
    flat, starts, ends = fold_map(text, casefold)
    needle = fold_map(term, casefold)[0]
    s = flat.find(needle) if needle else -1
    if s < 0 or flat.find(needle, s + 1) >= 0:
        return None
    e = s + len(needle)
    if (s and starts[s - 1] == starts[s]) \
            or (e < len(starts) and starts[e] == starts[e - 1]):
        return None
    return (starts[s], ends[e - 1])


def fold_dashes(text: str) -> str:
    """``text`` with the wave dash and the minus/hyphen/dash variants NFKC
    keeps apart (〜 U+301C, ‐ ‑ ‒ – — ― U+2010-2015, − U+2212) written as
    ASCII ``~`` and ``-``. One char maps to one char, so offsets hold."""
    return text.translate(str.maketrans("\u301c\u2010\u2011\u2012\u2013\u2014\u2015\u2212",
                                        "~-------"))


def locate_quote_span(body: str, quote: str, *, dashes: bool = False) -> tuple[int, int] | None:
    """Find quote's UNIQUE codepoint span in body. Ambiguous or absent
    quotes get no span — never a guessed one (INV-07, AT-029).

    Exact match first; if absent, retry after NFKC normalization with
    all whitespace removed — the rule extract_llm's grounded() checks —
    and map the span back to original codepoints. Models routinely emit
    quotes with inserted/altered whitespace or width variants — the
    located span is still unique and the caller stores body[s:e]
    verbatim, so span equality holds. ``dashes`` also folds the dash and
    wave-dash variants (:func:`fold_dashes`) when nothing else located;
    it is off by default because it changes which quotes the stored
    results keep."""
    if not body or not quote or not quote.strip():
        return None
    first = body.find(quote)
    if first >= 0 and body.find(quote, first + 1) < 0:
        return (first, first + len(quote))
    if first >= 0:
        return None
    span = fold_find(body, quote)
    if span is None and dashes and fold_map(quote)[0] not in fold_map(body)[0]:
        span = fold_find(fold_dashes(body), fold_dashes(quote))
    return span


def quote_ambiguous(body: str, quote: str, *, dashes: bool = False) -> bool:
    """True when ``locate_quote_span`` refuses ``quote`` because ``body``
    holds it more than once (verbatim, or after its folding) — the quote
    is there, but only a longer quote can name one place."""
    if not body or not isinstance(quote, str) or not quote.strip():
        return False
    first = body.find(quote)
    if first >= 0:
        return body.find(quote, first + 1) >= 0
    flat, needle = fold_map(body)[0], fold_map(quote)[0]
    if dashes and needle not in flat:
        flat, needle = fold_map(fold_dashes(body))[0], fold_map(fold_dashes(quote))[0]
    start = flat.find(needle) if needle else -1
    return start >= 0 and flat.find(needle, start + 1) >= 0


def search_fold(text):
    """Search key: NFKC + casefold + whitespace removed (None stays None)."""
    if not isinstance(text, str):
        return None
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def text_chunks(text: str, size: int = 3000) -> list:
    """Split into <=size chunks at line/sentence boundaries, hard-
    splitting only as a last resort. The concatenation of all chunks is
    the original text — full coverage, never head-only processing
    (§12.3, AT-017)."""
    if type(size) is not int or size < 1:
        raise ValueError("chunk_size_must_be_positive_integer")
    if not text:
        return []
    if len(text) <= size:
        return [text]
    out, buf = [], ""
    for seg in re.split(r"(?<=\n)", text):
        if len(buf) + len(seg) <= size:
            buf += seg
            continue
        if buf:
            out.append(buf)
            buf = ""
        start = 0
        while len(seg) - start > size:
            cut = max(seg.rfind("。", start, start + size),
                      seg.rfind("\n", start, start + size)) + 1
            if cut <= start:
                cut = start + size
            out.append(seg[start:cut])
            start = cut
        buf = seg[start:]
    if buf:
        out.append(buf)
    return out


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect — credentials (bearer/bot token) must never
    ride to a host we did not address."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def no_proxy_opener(*handlers):
    """Opener with environment proxies disabled — LLM/Discord/MCS calls
    must not silently route through a configured HTTP proxy."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), *handlers)
