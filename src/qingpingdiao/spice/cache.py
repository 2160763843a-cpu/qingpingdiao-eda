"""Deterministic disk-backed SPICE simulation cache for ngspice runs."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import zlib
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import ValidationError

from qingpingdiao.spice.schemas import SimulationRequest, SimulationResult

CACHE_SCHEMA_VERSION = "qpd-sim-cache-v1"
DEFAULT_MAX_ENTRIES = 2000
_DISABLED_ENV_VALUES = frozenset({"0", "false", "no", "off"})

# Match .include / .inc / .lib directives with optional single/double quotes around path
_INCLUDE_LIB_RE = re.compile(
    r"""^\s*\.(?:include|inc|lib)\s+(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.IGNORECASE,
)

_LOCKS_GUARD = threading.Lock()
_DIR_LOCKS: dict[str, threading.RLock] = {}


def _lock_for_dir(path: Path) -> threading.RLock:
    """Return a process-wide reentrant lock scoped to ``path``."""
    try:
        key = str(path.resolve())
    except OSError:
        key = str(path)
    with _LOCKS_GUARD:
        lock = _DIR_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _DIR_LOCKS[key] = lock
        return lock


def is_sim_cache_disabled() -> bool:
    """Return True when ``QPD_SIM_CACHE`` explicitly disables caching."""
    raw = os.environ.get("QPD_SIM_CACHE", "").strip().lower()
    return raw in _DISABLED_ENV_VALUES


def _sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file on disk."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def extract_include_file_hashes(prepared_netlist: str) -> dict[str, str]:
    """Hash external files referenced by ``.include`` / ``.lib`` directives if present on disk."""
    hashes: dict[str, str] = {}
    for line in prepared_netlist.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        match = _INCLUDE_LIB_RE.match(line)
        if not match:
            continue
        raw_path = match.group(1) or match.group(2) or match.group(3)
        if not raw_path:
            continue
        candidate = Path(raw_path).expanduser()
        try:
            if not candidate.is_file():
                continue
            resolved = str(candidate.resolve())
            if resolved not in hashes:
                hashes[resolved] = _sha256_file(candidate)
        except OSError:
            continue
    return dict(sorted(hashes.items()))


def _normalize_include_hashes(
    include_files_content_hashes: Mapping[str, str] | Iterable[str | tuple[str, str]] | None,
    prepared_netlist: str,
) -> list[list[str]] | list[str]:
    """Return a deterministically sorted representation of included file content hashes."""
    if include_files_content_hashes is None:
        extracted = extract_include_file_hashes(prepared_netlist)
        return [[k, v] for k, v in sorted(extracted.items())]

    if isinstance(include_files_content_hashes, Mapping):
        return [[str(k), str(v)] for k, v in sorted(include_files_content_hashes.items())]

    items = list(include_files_content_hashes)
    tuple_items = [item for item in items if isinstance(item, tuple) and len(item) == 2]
    if len(tuple_items) == len(items):
        pairs = sorted((str(k), str(v)) for k, v in tuple_items)
        return [[k, v] for k, v in pairs]
    return sorted(str(item) for item in items)


def build_cache_key(
    prepared_netlist: str,
    request: SimulationRequest,
    ngspice_version: str,
    include_files_content_hashes: Mapping[str, str] | Iterable[str | tuple[str, str]] | None = None,
) -> str:
    """Compute a deterministic SHA-256 cache key for a prepared SPICE simulation."""
    normalized_includes = _normalize_include_hashes(
        include_files_content_hashes,
        prepared_netlist,
    )
    parasitics_flag = bool(
        getattr(request, "include_parasitics", getattr(request, "parasitics", True))
    )
    payload = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "ngspice_version": (ngspice_version or "").strip(),
        "prepared_netlist": prepared_netlist,
        "include_files_content_hashes": normalized_includes,
        "sim_type": request.sim_type,
        "probe_nodes": list(request.probe_nodes),
        "temperatures": [float(t) for t in request.temperatures],
        "include_parasitics": parasitics_flag,
        "timeout_s": int(request.timeout_s),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SimulationCache:
    """Thread-safe, disk-backed gzip-JSON cache for successful ngspice runs."""

    build_cache_key = staticmethod(build_cache_key)

    def __init__(
        self,
        cache_dir: Path | str | None = None,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self._explicit_cache_dir: Path | None = Path(cache_dir) if cache_dir is not None else None
        self.max_entries: int = max(1, int(max_entries))

    @property
    def enabled(self) -> bool:
        """Return True unless caching is globally disabled via ``QPD_SIM_CACHE``."""
        return not is_sim_cache_disabled()

    @property
    def cache_dir(self) -> Path:
        """Resolve the active cache directory (explicit arg > env > ~/.qingpingdiao/sim_cache)."""
        if self._explicit_cache_dir is not None:
            return self._explicit_cache_dir
        env_dir = os.environ.get("QPD_SIM_CACHE_DIR", "").strip()
        if env_dir:
            return Path(env_dir)
        return Path.home() / ".qingpingdiao" / "sim_cache"

    def entry_path(self, key: str) -> Path:
        """Return the on-disk path for a SHA-256 cache key."""
        return self.cache_dir / f"{key}.json.gz"

    def get(self, key: str) -> SimulationResult | None:
        """Fetch a cached ``SimulationResult`` with ``cache_hit=True``, or ``None`` on miss."""
        if not self.enabled:
            return None

        target_dir = self.cache_dir
        dest_path = target_dir / f"{key}.json.gz"
        lock = _lock_for_dir(target_dir)

        with lock:
            if not dest_path.is_file():
                return None
            try:
                raw_compressed = dest_path.read_bytes()
                raw_json = gzip.decompress(raw_compressed).decode("utf-8")
                envelope = json.loads(raw_json)
                if (
                    not isinstance(envelope, dict)
                    or envelope.get("schema_version") != CACHE_SCHEMA_VERSION
                    or envelope.get("cache_key") != key
                    or not isinstance(envelope.get("result"), dict)
                ):
                    raise ValueError("Invalid cache envelope metadata")
                result = SimulationResult.model_validate(envelope["result"])
                if not result.ok or result.sim_type == "monte_carlo":
                    raise ValueError("Invalid cached result status")
            except (
                OSError,
                EOFError,
                zlib.error,
                UnicodeDecodeError,
                ValueError,
                TypeError,
                ValidationError,
            ):
                dest_path.unlink(missing_ok=True)
                return None

            try:
                os.utime(dest_path, None)
            except OSError:
                pass

            return result.model_copy(update={"cache_hit": True})

    def put(self, key: str, result: SimulationResult) -> bool:
        """Atomically persist a successful ``SimulationResult`` to disk."""
        if not self.enabled or not result.ok or result.sim_type == "monte_carlo":
            return False

        envelope = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "cache_key": key,
            "result": result.model_copy(update={"cache_hit": False}).model_dump(mode="json"),
        }
        payload_bytes = gzip.compress(
            json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            compresslevel=6,
        )

        target_dir = self.cache_dir
        dest_path = target_dir / f"{key}.json.gz"
        lock = _lock_for_dir(target_dir)

        with lock:
            target_dir.mkdir(parents=True, exist_ok=True)
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=target_dir,
                    prefix=f".tmp_{key[:12]}_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(payload_bytes)
                    tmp_file.flush()
                os.replace(tmp_path, dest_path)
                tmp_path = None
            except OSError:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
                return False

            self._prune_if_needed_locked(target_dir)
            return True

    def clear(self) -> int:
        """Remove all cached entries from the active cache directory."""
        target_dir = self.cache_dir
        lock = _lock_for_dir(target_dir)
        removed = 0
        with lock:
            if not target_dir.is_dir():
                return 0
            for entry in target_dir.iterdir():
                if entry.is_file() and entry.name.endswith(".json.gz"):
                    try:
                        entry.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        continue
        return removed

    def _prune_if_needed_locked(self, target_dir: Path) -> int:
        """Evict the oldest 20% of cache entries by mtime when capacity exceeds ``max_entries``."""
        entries: list[tuple[float, Path]] = []
        try:
            with os.scandir(target_dir) as it:
                for de in it:
                    if not de.name.endswith(".json.gz") or not de.is_file():
                        continue
                    try:
                        entries.append((de.stat().st_mtime, Path(de.path)))
                    except OSError:
                        continue
        except OSError:
            return 0

        total = len(entries)
        if total <= self.max_entries:
            return 0

        entries.sort(key=lambda item: item[0])
        prune_count = max(total - self.max_entries, max(1, math.ceil(total * 0.20)))
        removed = 0
        for _, path in entries[:prune_count]:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed
