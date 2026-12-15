"""SettingsManager — Sprint 6h₇b · Phase 5a-iii-β · §B/§C/§D.

Pi parity: ``packages/coding-agent/src/core/settings-manager.ts:241-1067``
(SHA ``734e08edf82ff315bc3d96472a6ebfa69a1d8016``).

Standalone port of Pi's ``SettingsManager`` class with:

- 3 static factories (:meth:`create`, :meth:`from_storage`,
  :meth:`in_memory`).
- :meth:`reload` 5-step lifecycle (Pi `:403-429`).
- :meth:`migrate_settings` 4 transforms (Pi `:334-393`).
- :meth:`_persist_scoped_settings` re-read-merge write (Pi `:493-522`).
- :meth:`deep_merge_settings` recursive merge helper (Pi `:116-144`).
- ~80 getters / setters mirroring Pi `:395-1066` verbatim. Pi
  ``camelCase`` method names are converted to ``snake_case`` per Aelix
  convention; Pi names cited in docstrings.
- Modification tracking (P-429): ``_modified_fields`` /
  ``_modified_nested_fields`` + project equivalents, cleared AFTER a
  successful write and BEFORE :meth:`reload` remerge.
- Async write queue via :class:`asyncio.Lock` (Aelix replacement for
  Pi's ``writeQueue: Promise<void>`` chaining; serializes writes from
  the same event loop). Cross-process serialization stays in
  :class:`aelix_ai.settings.storage.FileSettingsStorage` via
  ``fcntl.flock``.

Env-var fallbacks (Aelix-retained per Pi parity — documented in
ADR-0091; ``AELIX_*`` rename deferred to Phase 5b TUI surface):

- ``PI_CLEAR_ON_SHRINK == "1"`` — fallback for ``terminal.clearOnShrink``.
- ``PI_HARDWARE_CURSOR == "1"`` — fallback for ``showHardwareCursor``.

Clamp ranges (Pi parity):

- ``editor_padding_x`` clamped to ``[0, 3]`` (Pi `:1039`).
- ``autocomplete_max_visible`` clamped to ``[3, 20]`` (Pi `:1049`).
- ``tool_card_max_lines`` clamped to ``[3, 40]`` (Issue #66, aelix-original).
- ``image_width_cells`` clamped to ``[1, ∞)`` (Pi `:924, :931`).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, is_dataclass
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

from aelix_ai.settings.storage import (
    FileSettingsStorage,
    InMemorySettingsStorage,
    SettingsStorage,
    _AsyncLockRegistry,
    default_settings_path,
)
from aelix_ai.settings.types import (
    DEFAULT_TOOL_CARD_MAX_LINES,
    NESTED_JSON_TO_PY,
    NESTED_PY_TO_JSON,
    SETTINGS_JSON_TO_PY,
    SETTINGS_NESTED_CLASSES,
    SETTINGS_PY_TO_JSON,
    CompactionSettings,
    CompletedThinkingDisplay,
    DefaultProjectTrust,
    DoubleEscapeAction,
    ExtensionSourceObject,
    FeaturesSettings,
    FollowUpMode,
    ImageSettings,
    PackageSource,
    PackageSourceObject,
    ProviderRetrySettings,
    ResumeTranscript,
    RetrySettings,
    Settings,
    SettingsError,
    SettingsScope,
    SteeringMode,
    TerminalSettings,
    ThinkingBudgetsSettings,
    ThinkingLevel,
    TransportSetting,
    TreeFilterMode,
    WarningSettings,
)

_LOG = logging.getLogger(__name__)


# === JSON boundary helpers ===
# Pi JSON uses camelCase verbatim; Aelix internal Python uses
# snake_case. Translation happens at the JSON read/write boundary only.


def _nested_class_for_field(py_field: str) -> type | None:
    return SETTINGS_NESTED_CLASSES.get(py_field)


def _json_dict_to_settings(raw: dict[str, Any]) -> Settings:
    """Convert a Pi-shape JSON dict (camelCase) to a :class:`Settings`."""

    kwargs: dict[str, Any] = {}
    for json_key, value in raw.items():
        py_field = SETTINGS_JSON_TO_PY.get(json_key)
        if py_field is None:
            # Unknown field — drop silently (Pi parity: TS strips unknown
            # via the typed ``settings as Settings`` cast).
            continue
        nested_cls = _nested_class_for_field(py_field)
        if nested_cls is not None and isinstance(value, dict):
            kwargs[py_field] = _json_dict_to_nested(nested_cls, value)
        elif py_field == "packages" and isinstance(value, list):
            kwargs[py_field] = _json_list_to_packages(value)
        elif py_field == "extension_sources" and isinstance(value, list):
            kwargs[py_field] = _json_list_to_ext_sources(value)
        else:
            kwargs[py_field] = value
    return Settings(**kwargs)


def _json_dict_to_nested(cls: type, raw: dict[str, Any]) -> Any:
    """Hydrate a nested dataclass instance from a Pi-shape JSON dict."""

    json_to_py = NESTED_JSON_TO_PY.get(cls.__name__, {})
    kwargs: dict[str, Any] = {}
    for json_key, value in raw.items():
        py_field = json_to_py.get(json_key)
        if py_field is None:
            continue
        # RetrySettings.provider is itself a nested ProviderRetrySettings.
        if (
            cls is RetrySettings
            and py_field == "provider"
            and isinstance(value, dict)
        ):
            kwargs[py_field] = _json_dict_to_nested(
                ProviderRetrySettings, value
            )
        else:
            kwargs[py_field] = value
    return cls(**kwargs)


def _json_list_to_packages(raw: list[Any]) -> list[PackageSource]:
    """Convert a Pi JSON ``packages`` list to the Aelix union shape."""

    out: list[PackageSource] = []
    for item in raw:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            json_to_py = NESTED_JSON_TO_PY.get("PackageSourceObject", {})
            kwargs: dict[str, Any] = {}
            for json_key, value in item.items():
                py_field = json_to_py.get(json_key)
                if py_field is None:
                    continue
                kwargs[py_field] = value
            out.append(PackageSourceObject(**kwargs))
        else:
            # Malformed entry — drop silently for Pi parity.
            continue
    return out


def _json_list_to_ext_sources(raw: list[Any]) -> list[ExtensionSourceObject]:
    """Convert a JSON ``extensionSources`` list to :class:`ExtensionSourceObject`.

    Aelix-original (#32-A). Each entry is an object ``{spec, kind, name?}``; a
    malformed entry (missing ``spec``, wrong type) is dropped silently, matching
    the ``packages`` decoder's Pi-parity leniency (a bad settings file must not
    abort load).
    """

    out: list[ExtensionSourceObject] = []
    json_to_py = NESTED_JSON_TO_PY.get("ExtensionSourceObject", {})
    for item in raw:
        if not isinstance(item, dict):
            continue
        kwargs: dict[str, Any] = {}
        for json_key, value in item.items():
            py_field = json_to_py.get(json_key)
            if py_field is None:
                continue
            kwargs[py_field] = value
        # A source with no spec is meaningless — drop it (never resolves an
        # install, and would render as a blank Sources-tab row).
        if not kwargs.get("spec"):
            continue
        out.append(ExtensionSourceObject(**kwargs))
    return out


def _settings_to_json_dict(settings: Settings) -> dict[str, Any]:
    """Convert a :class:`Settings` to a Pi-shape JSON dict (camelCase).

    Omits fields that are :data:`None` so the on-disk file stays
    Pi-shaped (Pi uses ``?:`` optionals which serialize to ``undefined``
    → missing in JSON).
    """

    out: dict[str, Any] = {}
    for py_field, json_key in SETTINGS_PY_TO_JSON.items():
        value = getattr(settings, py_field, None)
        if value is None:
            continue
        if py_field == "packages":
            out[json_key] = [_package_to_json(p) for p in value]
        elif py_field == "extension_sources":
            out[json_key] = [_ext_source_to_json(s) for s in value]
        elif _nested_class_for_field(py_field) is not None:
            out[json_key] = _nested_to_json_dict(value)
        else:
            out[json_key] = _scalar_or_list_to_json(value)
    return out


def _nested_to_json_dict(obj: Any) -> dict[str, Any]:
    """Convert a nested dataclass instance to its Pi-shape JSON dict."""

    if obj is None or not is_dataclass(obj):
        return {}
    py_to_json = NESTED_PY_TO_JSON.get(type(obj).__name__, {})
    out: dict[str, Any] = {}
    for f in dataclass_fields(obj):
        value = getattr(obj, f.name)
        if value is None:
            continue
        json_key = py_to_json.get(f.name, f.name)
        if isinstance(value, ProviderRetrySettings):
            out[json_key] = _nested_to_json_dict(value)
        else:
            out[json_key] = value
    return out


def _package_to_json(p: PackageSource) -> Any:
    if isinstance(p, str):
        return p
    return _nested_to_json_dict(p)


def _ext_source_to_json(s: ExtensionSourceObject) -> dict[str, Any]:
    """Serialize an :class:`ExtensionSourceObject` to its JSON object form.

    ``name`` is omitted when :data:`None` (Pi-style optional → missing key),
    mirroring :func:`_nested_to_json_dict`'s None-skip.
    """

    return _nested_to_json_dict(s)


def _scalar_or_list_to_json(value: Any) -> Any:
    # Defensive copy for lists so callers can mutate without affecting
    # the in-memory settings.
    if isinstance(value, list):
        return list(value)
    return value


def deep_merge_settings(base: Settings, overrides: Settings) -> Settings:
    """Pi parity: ``settings-manager.ts:116-144`` ``deepMergeSettings``.

    Per-field deep merge: ``overrides`` wins on conflict; nested
    dataclasses merge field-by-field (overrides take precedence per
    nested key); ``None`` values in ``overrides`` are SKIPPED (matching
    Pi's ``if (overrideValue === undefined) continue`` guard). Lists +
    primitives — override value wins outright.
    """

    result = copy.deepcopy(base)
    for f in dataclass_fields(overrides):
        override_value = getattr(overrides, f.name)
        if override_value is None:
            continue
        base_value = getattr(result, f.name)
        # Nested dataclass merge (recursive per-field).
        if (
            is_dataclass(override_value)
            and not isinstance(override_value, type)
            and is_dataclass(base_value)
            and not isinstance(base_value, type)
        ):
            merged = copy.deepcopy(base_value)
            for inner in dataclass_fields(override_value):
                inner_val = getattr(override_value, inner.name)
                if inner_val is not None:
                    setattr(merged, inner.name, copy.deepcopy(inner_val))
            setattr(result, f.name, merged)
        else:
            setattr(result, f.name, copy.deepcopy(override_value))
    return result


# #369 — pi @ ``b223082bb`` ``settings-manager.ts:664`` verbatim.
_PROJECT_NOT_TRUSTED_WRITE = "Project is not trusted; refusing to write project settings"


def _string_list(value: object) -> list[str]:
    """A defensive copy of a path list, or ``[]`` when the file held something else (#511).

    ``list(value or [])`` turned ``"skills": "pdf"`` into ``["p", "d", "f"]``
    for every reader of these getters (RPC ``settings/get`` among them); a
    member that is not a string is dropped rather than passed on.
    """

    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str)]


class _EditAbandoned(Exception):
    """The ``edit_list`` that started a transaction was cancelled before its builder ran."""


class SettingsFileError(Exception):
    """A settings file :meth:`SettingsManager.edit_list` will not write (#511, ADR-0279 D4).

    Raised for a file that did not load, does not parse, or holds a value of
    the wrong shape under the key being edited. The message names the file.
    """


@dataclass(frozen=True)
class SettingsSnapshot:
    """The in-memory settings of one moment, for :meth:`SettingsManager.restore` (#663).

    Aelix-additive (ADR-0289 D2). Opaque. The two scopes are copies (Codex R07,
    verify V5): a setter changes the global scope in place, so a reference
    would follow every write made after the snapshot. ``revision`` is the
    manager's write count when it was taken, which :meth:`SettingsManager.restore`
    reads to keep the writes made since.
    """

    global_settings: Settings
    project_settings: Settings
    global_load_error: BaseException | None
    project_load_error: BaseException | None
    project_trusted: bool
    modified_fields: frozenset[str]
    modified_nested_fields: tuple[tuple[str, frozenset[str]], ...]
    modified_project_fields: frozenset[str]
    modified_project_nested_fields: tuple[tuple[str, frozenset[str]], ...]
    revision: int


def _carry_write(source: Settings, target: Settings, name: str, nested: str | None) -> None:
    """Copy one written field — or, for a nested write, its one key — from *source* into *target*."""

    value = getattr(source, name, None)
    holder = getattr(target, name, None)
    if nested is not None and value is not None and is_dataclass(holder):
        setattr(holder, nested, copy.deepcopy(getattr(value, nested, None)))
    else:
        setattr(target, name, copy.deepcopy(value))


def _is_dotted_dict_key(value: object, key: str) -> bool:
    """Whether *key* addresses one key two levels down the raw dict *value* (#947)."""

    return isinstance(value, dict) and "." in key


def _merge_dotted_key(merged: dict[str, Any], value: object, key: str) -> None:
    """Set or remove ``<head>.<leaf>`` of *merged* from the in-memory *value* (#947).

    *merged* is the nested object as the file holds it, so the write changes
    one leaf and keeps every sibling the file has, whoever wrote it. A leaf
    this process holds as ``None``, or does not hold, is removed.
    """

    head, leaf = key.split(".", 1)
    held = value.get(head) if isinstance(value, dict) else None
    ours = held.get(leaf) if isinstance(held, dict) else None
    base = merged.get(head)
    inner: dict[str, Any] = dict(base) if isinstance(base, dict) else {}
    if ours is None:
        inner.pop(leaf, None)
    else:
        inner[leaf] = ours
    merged[head] = inner


class SettingsManager:
    """Pi parity: ``settings-manager.ts:241-1067`` ``SettingsManager``.

    Constructor is private by convention — callers should use one of
    the three static factories: :meth:`create`, :meth:`from_storage`,
    :meth:`in_memory`. Construction itself is synchronous (Pi parity);
    the three factories are also synchronous despite being typed as
    ``staticmethod`` here so they can be used in async + sync contexts
    without ``await``. :meth:`reload`, :meth:`flush`, and the setter
    side-effects are async (Aelix replaces Pi's ``Promise<void>``
    write-queue chain with :class:`asyncio.Lock`).
    """

    def __init__(
        self,
        storage: SettingsStorage,
        initial_global: Settings,
        initial_project: Settings,
        global_load_error: BaseException | None = None,
        project_load_error: BaseException | None = None,
        initial_errors: list[SettingsError] | None = None,
        project_trusted: bool = True,
    ) -> None:
        self._storage: SettingsStorage = storage
        # #369 (pi ``89a92207f``; lines below are pi @ ``b223082bb``): whether
        # the project scope is read and written at all. Default TRUSTED, as pi's
        # ``projectTrusted ?? true`` (``settings-manager.ts:442``), so embedders and unit tests keep the
        # merged view; the CLI builds untrusted and flips it after the trust
        # decision (``cli/entry.py``).
        self._project_trusted: bool = project_trusted
        self._global_settings: Settings = initial_global
        self._project_settings: Settings = initial_project
        self._global_load_error: BaseException | None = global_load_error
        self._project_load_error: BaseException | None = project_load_error
        self._errors: list[SettingsError] = list(initial_errors or [])
        self._settings: Settings = deep_merge_settings(
            initial_global, initial_project
        )
        # Modification tracking (Pi parity P-429).
        self._modified_fields: set[str] = set()
        self._modified_nested_fields: dict[str, set[str]] = {}
        self._modified_project_fields: set[str] = set()
        self._modified_project_nested_fields: dict[str, set[str]] = {}
        # Async write queue — single per-scope :class:`asyncio.Lock`.
        # Pi chains ``writeQueue: Promise<void>``; Aelix uses a lock to
        # serialize writes from the same event loop. Cross-process
        # serialization handled by :class:`FileSettingsStorage` flock.
        self._async_locks = _AsyncLockRegistry()
        # In-flight write tracking so :meth:`flush` can ``await`` them.
        self._pending_writes: set[asyncio.Task[None]] = set()
        # #663 (ADR-0289 D2, Codex R08) — every write to a scope in memory (a
        # setter, :meth:`edit_list`, a trust change) advances ``_revision``, and
        # each field remembers the last revision that wrote it, so
        # :meth:`restore` can tell a write made after its snapshot from what a
        # :meth:`reload` brought in. Bounded: one entry per field ever written.
        self._revision = 0
        self._written_at: dict[tuple[SettingsScope, str, str | None], int] = {}
        self._trust_changed_at = 0

    # === Static factories (Pi parity `:273-306`) ===

    @staticmethod
    def create(
        cwd: str | Path,
        agent_dir: str | Path | None = None,
        *,
        project_trusted: bool = True,
    ) -> SettingsManager:
        """Pi parity: ``settings-manager.ts:273-276`` ``SettingsManager.create``.

        ``project_trusted`` (#369, pi @ ``b223082bb``
        ``SettingsManagerCreateOptions`` ``:269-271``): ``False`` means the project ``.aelix/settings.json`` is
        neither opened nor written until :meth:`set_project_trusted` says so.
        The default is pi's (trusted). Every production construction site in
        ``aelix_coding_agent.cli`` passes it explicitly (pinned by
        ``tests/cli/test_project_settings_trust_369.py``).

        Resolves ``agent_dir`` via :func:`default_settings_path` when not
        supplied. Mirrors :func:`aelix_ai.oauth.auth_storage.default_auth_path`
        with the ``aelix/agent/`` directory.

        Sprint 6h₇b W5 MAJOR-3 fold-in: when ``AELIX_SETTINGS_PATH`` env
        override is set, the FULL override path (filename included) is
        honored end-to-end via :class:`FileSettingsStorage.global_path`.
        Without the explicit pass-through the storage layer silently
        dropped the override filename and reverted to
        ``<override_dir>/settings.json``.
        """

        override = os.environ.get("AELIX_SETTINGS_PATH")
        if override:
            override_path = Path(override)
            if agent_dir is None:
                agent_dir = override_path.parent
            storage = FileSettingsStorage(
                cwd, agent_dir, global_path=override_path
            )
        else:
            if agent_dir is None:
                # Use the same parent directory the default settings path
                # would resolve to.
                agent_dir = default_settings_path().parent
            storage = FileSettingsStorage(cwd, agent_dir)
        return SettingsManager.from_storage(
            storage, project_trusted=project_trusted
        )

    @staticmethod
    def from_storage(
        storage: SettingsStorage, *, project_trusted: bool = True
    ) -> SettingsManager:
        """Pi parity: ``settings-manager.ts:279-298`` ``SettingsManager.fromStorage``.

        ``project_trusted`` as in pi @ ``b223082bb`` ``fromStorageWithPaths``
        (``:437-464``): an
        untrusted manager never calls ``storage.with_lock("project", …)``.
        """

        global_settings, global_err = SettingsManager._try_load(
            storage, "global"
        )
        project_settings, project_err = SettingsManager._try_load(
            storage, "project", project_trusted
        )
        initial_errors: list[SettingsError] = []
        if global_err is not None:
            initial_errors.append(
                SettingsError(scope="global", error=global_err)
            )
        if project_err is not None:
            initial_errors.append(
                SettingsError(scope="project", error=project_err)
            )
        return SettingsManager(
            storage,
            global_settings,
            project_settings,
            global_err,
            project_err,
            initial_errors,
            project_trusted=project_trusted,
        )

    @staticmethod
    def in_memory(
        settings: Settings | dict[str, Any] | None = None,
        *,
        project_trusted: bool = True,
    ) -> SettingsManager:
        """Pi parity: ``settings-manager.ts:301-306`` ``SettingsManager.inMemory``.

        Accepts either a :class:`Settings` dataclass (Aelix-native) or a
        Pi-shape JSON dict (for test fidelity). The dict form runs
        through :meth:`migrate_settings` so callers can simulate legacy
        settings being upgraded on first read.

        Storage backend is :class:`InMemorySettingsStorage` — no disk I/O.
        The Protocol's ``with_lock`` callback is still invoked
        synchronously to populate state via the canonical read/write
        path; only the file-system layer is bypassed.
        """

        storage = InMemorySettingsStorage()
        if settings is None:
            initial_dict: dict[str, Any] = {}
        elif isinstance(settings, Settings):
            initial_dict = _settings_to_json_dict(settings)
        else:
            initial_dict = SettingsManager.migrate_settings(dict(settings))
        if initial_dict:
            storage.with_lock(
                "global", lambda _: json.dumps(initial_dict, indent=2)
            )
        return SettingsManager.from_storage(
            storage, project_trusted=project_trusted
        )

    @staticmethod
    def _load_from_storage(
        storage: SettingsStorage,
        scope: SettingsScope,
        project_trusted: bool = True,
    ) -> Settings:
        """Pi parity: ``settings-manager.ts:308-320`` ``loadFromStorage``.

        #369 (pi @ ``b223082bb`` ``:473-476``): an untrusted project scope is empty BEFORE any
        storage access, so the file is never opened, flock'd or parsed — a
        malformed untrusted file reports nothing either.
        """

        if scope == "project" and not project_trusted:
            return Settings()

        content_holder: list[str | None] = [None]

        def _read(current: str | None) -> str | None:
            content_holder[0] = current
            return None

        storage.with_lock(scope, _read)
        content = content_holder[0]
        if not content:
            return Settings()
        # pi ``JSON.parse(stripBom(content))``: a UTF-8 BOM (Notepad) is not an error.
        raw = json.loads(content.removeprefix("\ufeff"))
        migrated = SettingsManager.migrate_settings(raw)
        return _json_dict_to_settings(migrated)

    @staticmethod
    def _try_load(
        storage: SettingsStorage,
        scope: SettingsScope,
        project_trusted: bool = True,
    ) -> tuple[Settings, BaseException | None]:
        """Pi parity: ``settings-manager.ts:322-331`` ``tryLoadFromStorage``."""

        try:
            return (
                SettingsManager._load_from_storage(
                    storage, scope, project_trusted
                ),
                None,
            )
        except BaseException as exc:  # noqa: BLE001 — Pi parity
            return (Settings(), exc)

    # === Migration (Pi parity `:334-393`) ===

    @staticmethod
    def migrate_settings(settings: dict[str, Any]) -> dict[str, Any]:
        """Pi parity: ``settings-manager.ts:334-393`` ``migrateSettings``.

        In-place mutation of the JSON dict (Pi-shape camelCase keys),
        returns the migrated dict. 4 transforms:

        1. ``queueMode`` -> ``steeringMode`` (if target absent).
        2. ``websockets: bool`` -> ``transport: "websocket"|"sse"`` (if
           target absent).
        3. ``skills`` object form -> ``skills`` array + extract
           ``enableSkillCommands`` to top-level.
        4. ``retry.maxDelayMs`` -> ``retry.provider.maxRetryDelayMs``.
        """

        # 1. queueMode -> steeringMode
        if "queueMode" in settings and "steeringMode" not in settings:
            settings["steeringMode"] = settings["queueMode"]
            del settings["queueMode"]

        # 2. websockets boolean -> transport enum
        if (
            "transport" not in settings
            and isinstance(settings.get("websockets"), bool)
        ):
            settings["transport"] = (
                "websocket" if settings["websockets"] else "sse"
            )
            del settings["websockets"]

        # 3. skills object -> array (extract enableSkillCommands).
        # ORDERING: ``enableSkillCommands`` MUST be extracted to the
        # top level BEFORE the unconditional ``del settings["skills"]``
        # in the empty/None ``customDirectories`` branch. Pi parity
        # ``settings-manager.ts:348-366``. W4 MAJOR-2 fold-in.
        if (
            "skills" in settings
            and isinstance(settings["skills"], dict)
            and not isinstance(settings["skills"], list)
        ):
            skills_obj = settings["skills"]
            enable = skills_obj.get("enableSkillCommands")
            if (
                enable is not None
                and settings.get("enableSkillCommands") is None
            ):
                settings["enableSkillCommands"] = enable
            custom = skills_obj.get("customDirectories")
            if isinstance(custom, list) and len(custom) > 0:
                settings["skills"] = custom
            else:
                del settings["skills"]

        # 4. retry.maxDelayMs -> retry.provider.maxRetryDelayMs
        if (
            "retry" in settings
            and isinstance(settings["retry"], dict)
            and not isinstance(settings["retry"], list)
        ):
            retry_obj: dict[str, Any] = settings["retry"]
            provider_obj = retry_obj.get("provider")
            if not isinstance(provider_obj, dict):
                provider_obj = None
            max_delay = retry_obj.get("maxDelayMs")
            if isinstance(max_delay, (int, float)):
                existing_max_retry_delay = (
                    provider_obj.get("maxRetryDelayMs")
                    if provider_obj is not None
                    else None
                )
                if existing_max_retry_delay is None:
                    new_provider = (
                        dict(provider_obj) if provider_obj is not None else {}
                    )
                    new_provider["maxRetryDelayMs"] = max_delay
                    retry_obj["provider"] = new_provider
                retry_obj.pop("maxDelayMs", None)

        return settings

    # === Modification tracking (P-429) ===

    def _mark_modified(
        self, field_name: str, nested_key: str | None = None
    ) -> None:
        """Pi parity: ``settings-manager.ts:436-445`` ``markModified``."""

        self._modified_fields.add(field_name)
        if nested_key is not None:
            self._modified_nested_fields.setdefault(field_name, set()).add(
                nested_key
            )
        self._note_write("global", field_name, nested_key)

    def _mark_project_modified(
        self, field_name: str, nested_key: str | None = None
    ) -> None:
        """Pi parity: ``settings-manager.ts:447-456`` ``markProjectModified``."""

        self._modified_project_fields.add(field_name)
        if nested_key is not None:
            self._modified_project_nested_fields.setdefault(
                field_name, set()
            ).add(nested_key)
        self._note_write("project", field_name, nested_key)

    def _note_write(
        self, scope: SettingsScope, field_name: str, nested_key: str | None = None
    ) -> None:
        """#663 (ADR-0289 D2) — record that *field_name* (or its *nested_key*) was written now."""

        self._revision += 1
        self._written_at[(scope, field_name, nested_key)] = self._revision

    def _record_error(
        self, scope: SettingsScope, error: BaseException
    ) -> None:
        """Pi parity: ``settings-manager.ts:458-461`` ``recordError``."""

        self._errors.append(SettingsError(scope=scope, error=error))

    def _assert_project_trusted_for_write(self) -> None:
        """#369, pi @ ``b223082bb`` ``assertProjectTrustedForWrite`` (``:662-666``), text verbatim."""

        if not self._project_trusted:
            raise RuntimeError(_PROJECT_NOT_TRUSTED_WRITE)

    def _clear_modified_scope(self, scope: SettingsScope) -> None:
        """Pi parity: ``settings-manager.ts:463-472`` ``clearModifiedScope``."""

        if scope == "global":
            self._modified_fields.clear()
            self._modified_nested_fields.clear()
        else:
            self._modified_project_fields.clear()
            self._modified_project_nested_fields.clear()

    # === Project trust (#369, pi @ ``b223082bb`` ``settings-manager.ts:578-603``) ===

    def is_project_trusted(self) -> bool:
        """Pi parity: ``isProjectTrusted`` (pi @ ``b223082bb`` ``:578-580``)."""

        return self._project_trusted

    def set_project_trusted(self, trusted: bool) -> None:
        """Pi parity: ``setProjectTrusted`` (pi @ ``b223082bb`` ``:582-603``).

        Untrusted: the project scope becomes empty (and its load error is
        forgotten) without touching the file. Trusted: the project file is read
        now, and a load error is recorded for :meth:`drain_errors` exactly as at
        construction. Either way the project modification sets are cleared and
        the merged view is rebuilt. A no-op when the value does not change.
        """

        if self._project_trusted == trusted:
            return
        self._project_trusted = trusted
        self._revision += 1
        self._trust_changed_at = self._revision
        self._modified_project_fields.clear()
        self._modified_project_nested_fields.clear()
        if not trusted:
            self._project_settings = Settings()
            self._project_load_error = None
            self._settings = deep_merge_settings(
                self._global_settings, self._project_settings
            )
            return
        project_settings, project_err = SettingsManager._try_load(
            self._storage, "project", True
        )
        self._project_settings = project_settings
        self._project_load_error = project_err
        if project_err is not None:
            self._record_error("project", project_err)
        self._settings = deep_merge_settings(
            self._global_settings, self._project_settings
        )

    # === Public read surface ===

    def get_settings(self) -> Settings:
        """Pi parity: merged-view settings (Pi `settings`).

        Returns a deep copy so caller mutations don't leak into the
        manager.
        """

        return copy.deepcopy(self._settings)

    def get_global_settings(self) -> Settings:
        """Pi parity: ``settings-manager.ts:395-397`` ``getGlobalSettings``."""

        return copy.deepcopy(self._global_settings)

    def get_project_settings(self) -> Settings:
        """Pi parity: ``settings-manager.ts:399-401`` ``getProjectSettings``."""

        return copy.deepcopy(self._project_settings)

    # === reload + applyOverrides + drainErrors ===

    async def reload(self) -> None:
        """Pi parity: ``settings-manager.ts:403-429`` ``reload``.

        5-step lifecycle (P-425):

        1. Drain pending writes.
        2. Load global storage -> ``_global_settings`` (or capture error).
        3. Clear all 4 modification tracking sets (Pi `:414-417`).
        4. Load project storage -> ``_project_settings`` (or capture error).
           An untrusted project stays empty (#369, pi @ ``b223082bb``
           ``:623`` keeps ``projectTrusted`` across a reload).
        5. Re-merge via :func:`deep_merge_settings`.

        All or nothing (#663, ADR-0289; pi assigns as it goes): the two loads
        and the merge are computed first and committed together, so a reload
        that raises — the merge's ``copy.deepcopy`` on a deeply nested value
        (#658) — leaves every field as it was, the load errors unrecorded.
        """

        await self.flush()
        global_settings, global_err = SettingsManager._try_load(
            self._storage, "global"
        )
        project_settings, project_err = SettingsManager._try_load(
            self._storage, "project", self._project_trusted
        )
        next_global = global_settings if global_err is None else self._global_settings
        next_project = project_settings if project_err is None else self._project_settings
        merged = deep_merge_settings(next_global, next_project)

        self._global_settings = next_global
        self._global_load_error = global_err
        self._project_settings = next_project
        self._project_load_error = project_err
        self._modified_fields.clear()
        self._modified_nested_fields.clear()
        self._modified_project_fields.clear()
        self._modified_project_nested_fields.clear()
        self._settings = merged
        if global_err is not None:
            self._record_error("global", global_err)
        if project_err is not None:
            self._record_error("project", project_err)

    def snapshot(self) -> SettingsSnapshot:
        """What :meth:`restore` puts back: the settings in memory now (#663, ADR-0289).

        Aelix-additive. A ``/reload`` takes one before it reads the files again
        and restores it when the rebuild fails, so the harness rebuilt after the
        failure runs the settings the session was running with — the files may
        still hold whatever made the rebuild fail. The scopes are copied.
        """

        return SettingsSnapshot(
            global_settings=copy.deepcopy(self._global_settings),
            project_settings=copy.deepcopy(self._project_settings),
            global_load_error=self._global_load_error,
            project_load_error=self._project_load_error,
            project_trusted=self._project_trusted,
            modified_fields=frozenset(self._modified_fields),
            modified_nested_fields=tuple(
                (k, frozenset(v)) for k, v in self._modified_nested_fields.items()
            ),
            modified_project_fields=frozenset(self._modified_project_fields),
            modified_project_nested_fields=tuple(
                (k, frozenset(v)) for k, v in self._modified_project_nested_fields.items()
            ),
            revision=self._revision,
        )

    def restore(self, snapshot: SettingsSnapshot) -> None:
        """Put back the settings :meth:`snapshot` took, keeping every write made since (#663).

        Aelix-additive (ADR-0289 D2). Nothing is written. The order (Codex R08):
        the snapshot's scopes first; then every setter write and
        :meth:`edit_list` made after it — each one done, so on disk or queued
        for it — again, with the value it left in memory (a nested write, its
        key alone); a trust decision made since is kept, with the project scope
        it read. What a :meth:`reload` alone brought in is dropped. The merged
        view is rebuilt from the two scopes (verify V5), and a field stays
        marked modified when either side had it so.
        """

        global_settings = copy.deepcopy(snapshot.global_settings)
        project_settings = copy.deepcopy(snapshot.project_settings)
        project_load_error = snapshot.project_load_error
        project_trusted = snapshot.project_trusted
        keep_project = self._trust_changed_at > snapshot.revision
        if keep_project:
            project_settings = copy.deepcopy(self._project_settings)
            project_load_error = self._project_load_error
            project_trusted = self._project_trusted
        for (scope, name, nested), at in self._written_at.items():
            if at <= snapshot.revision or (scope == "project" and keep_project):
                continue
            if scope == "global":
                _carry_write(self._global_settings, global_settings, name, nested)
            else:
                _carry_write(self._project_settings, project_settings, name, nested)

        def _union(
            before: tuple[tuple[str, frozenset[str]], ...], now: dict[str, set[str]]
        ) -> dict[str, set[str]]:
            merged = {k: set(v) for k, v in before}
            for k, v in now.items():
                merged.setdefault(k, set()).update(v)
            return merged

        self._global_settings = global_settings
        self._project_settings = project_settings
        self._settings = deep_merge_settings(global_settings, project_settings)
        self._global_load_error = snapshot.global_load_error
        self._project_load_error = project_load_error
        self._project_trusted = project_trusted
        self._modified_fields = set(snapshot.modified_fields) | self._modified_fields
        self._modified_nested_fields = _union(
            snapshot.modified_nested_fields, self._modified_nested_fields
        )
        if not keep_project:
            # A trust change clears the project's modification sets
            # (:meth:`set_project_trusted`); kept, they stay as it left them.
            self._modified_project_fields = (
                set(snapshot.modified_project_fields) | self._modified_project_fields
            )
            self._modified_project_nested_fields = _union(
                snapshot.modified_project_nested_fields, self._modified_project_nested_fields
            )

    def apply_overrides(self, overrides: Settings) -> None:
        """Pi parity: ``settings-manager.ts:432-434`` ``applyOverrides``."""

        self._settings = deep_merge_settings(self._settings, overrides)

    def drain_errors(self) -> list[SettingsError]:
        """Pi parity: ``settings-manager.ts:560-564`` ``drainErrors``."""

        drained = list(self._errors)
        self._errors = []
        return drained

    async def flush(self) -> None:
        """Pi parity: ``settings-manager.ts:556-558`` ``flush``.

        Awaits any in-flight write tasks scheduled by setters. Pi chains
        the ``writeQueue: Promise<void>`` synchronously inside the
        single-loop Node runtime; Aelix tracks pending tasks explicitly
        so :meth:`flush` can ``await`` them.
        """

        # Snapshot pending and await each. New tasks scheduled during
        # the wait will be appended; the loop drains until empty.
        while self._pending_writes:
            pending = list(self._pending_writes)
            await asyncio.gather(*pending, return_exceptions=True)
            # Remove completed tasks (defensive — the task itself does
            # this via the done callback).
            for t in pending:
                self._pending_writes.discard(t)

    # === #511 (ADR-0279 D4) — the list edit the resource panels write through ===

    def load_error(self, scope: SettingsScope) -> BaseException | None:
        """Why *scope*'s file did not load, or ``None``.

        A scope with a load error is never written by the setters (pi skips
        the write so the broken file is not overwritten by an empty in-memory
        copy, ``_enqueue_write``); :meth:`edit_list` refuses it up front, and
        the panels name this error instead of reporting a save.
        """

        return self._global_load_error if scope == "global" else self._project_load_error

    def scope_path(self, scope: SettingsScope) -> Path | None:
        """The file behind *scope*, or ``None`` for a storage with no files (tests)."""

        path = getattr(self._storage, "global_path" if scope == "global" else "project_path", None)
        return path if isinstance(path, Path) else None

    def _scope_label(self, scope: SettingsScope) -> str:
        path = self.scope_path(scope)
        return str(path) if path is not None else f"the {scope} settings"

    def _parse_scope_text(self, scope: SettingsScope, current: str | None) -> dict[str, Any]:
        """The file's JSON object AS WRITTEN — no migration, so unrelated keys stay as they are."""

        if not current:
            return {}
        try:
            parsed = json.loads(current.removeprefix("\ufeff"))  # pi ``stripBom``
        except ValueError as exc:
            raise SettingsFileError(f"{self._scope_label(scope)} is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise SettingsFileError(f"{self._scope_label(scope)} does not hold a JSON object")
        return parsed

    def _list_under(self, scope: SettingsScope, data: dict[str, Any], key: str) -> object:
        """The value of *key* as the loader would read it.

        Only ``skills`` has a legacy shape — pi's ``{"customDirectories": [...],
        "enableSkillCommands": ...}`` object, which :meth:`migrate_settings`
        turns into the array. A WELL-FORMED one reads as its directories. A
        malformed one (``customDirectories`` not a list of strings) is one the
        migration would delete without a word, so it is refused here instead.
        """

        raw = data.get(key)
        if key == "skills" and isinstance(raw, dict):
            directories = raw.get("customDirectories")
            if directories is None:
                return None
            if isinstance(directories, list) and all(isinstance(d, str) for d in directories):
                return list(directories)
            raise SettingsFileError(
                f'"skills" in {self._scope_label(scope)} is the old object form with a '
                "malformed customDirectories; fix it by hand before saving here"
            )
        return raw

    def _transact(self, scope: SettingsScope, fn: Callable[[str | None], str | None]) -> None:
        """The storage's cross-process transaction when it has one, else ``with_lock``."""

        transact = getattr(self._storage, "transact", None)
        if callable(transact):
            transact(scope, fn)
        else:
            self._storage.with_lock(scope, fn)

    def read_list(self, scope: SettingsScope, key: str) -> object:
        """The raw value of the JSON *key* in *scope*'s file, read from disk now.

        ``None`` when the key or the file is absent, and for an untrusted
        project — whose file is never opened, locked or stat'ed (ADR-0252 §A,
        ADR-0279 D3). A file that cannot be read or does not parse raises
        (:class:`SettingsFileError` for the latter); a value of the wrong shape
        is returned as it is, for the caller to warn about.
        """

        if scope == "project" and not self._project_trusted:
            return None
        holder: list[object] = [None]

        def _read(current: str | None) -> str | None:
            holder[0] = self._list_under(scope, self._parse_scope_text(scope, current), key)
            return None

        reader = getattr(self._storage, "read", None)
        if callable(reader):
            # Lock-free and strict: writes replace the file atomically, so a
            # reader sees one whole version, and a panel's snapshot never waits
            # on another session's lock (V6).
            text = reader(scope)
            _read(text if isinstance(text, str) else None)
        else:
            self._storage.with_lock(scope, _read)
        return holder[0]

    async def edit_list(
        self,
        scope: SettingsScope,
        key: str,
        fn: Callable[[list[str]], list[str]] | Callable[[list[str] | None], list[str] | None],
        *,
        nullable: bool = False,
        may_create: bool = True,
    ) -> list[str]:
        """Apply *fn* to the list under JSON *key* as it is ON DISK now, and write the result.

        Unlike the setters this never writes an in-memory snapshot: *fn* sees
        the file's current list inside the storage's cross-process transaction
        (``FileSettingsStorage.transact``: a stable sidecar lock taken before
        the read, a strict read, an exclusively created temp file), so a hand
        edit or another session's save made after this one loaded is kept. It
        JOINS the scope's write queue: setter writes already queued land first,
        and it holds the same in-process lock their tasks take. And unlike the
        setters it never records-and-skips: an untrusted project (checked
        again after the queue drains, so a revocation meanwhile is honoured), a
        scope whose file did not load, a file that cannot be read or does not
        parse now, a value under *key* that is not a list of strings, and an
        I/O error all RAISE, so a caller cannot report a save that did not
        happen.

        An unchanged list writes nothing, so the file stays byte-identical. An
        empty result removes the key — unless *nullable* (#510, ``defaultTools``,
        Codex F04): then *fn* is given ``None`` for an absent key and an
        explicit ``[]`` as ``[]``, its ``None`` removes the key and its ``[]``
        is written as ``[]``, because there an empty list is not the same
        setting as none. Every other key is written back exactly
        as it was read — not migrated — and the text is ``indent=2`` like every
        other settings write. On success the in-memory scope takes exactly the
        list written and forgets a pending setter change to the same key, so a
        later setter snapshot cannot overwrite it. Returns the list now on disk.

        The trust check runs again INSIDE the transaction, after its lock is
        taken. A call cancelled while it waits for the lock writes nothing; one
        cancelled after its list was built cannot stop that write, and the
        in-memory scope takes the list when the write ends (round 2, R3).

        With *may_create* false, a file that does not exist when the lock is
        held raises instead of being created (ADR-0305 D6): creating
        ``.aelix/settings.json`` puts the folder under project trust, so its
        caller asks first, and a file deleted after that check is not
        re-created without the question.
        """

        if scope == "project":
            self._assert_project_trusted_for_write()
        error = self.load_error(scope)
        if error is not None:
            raise SettingsFileError(f"{self._scope_label(scope)} did not load: {error}")
        # A setter's write already queued lands first, so this edit builds on it
        # instead of being overwritten by its older snapshot afterwards.
        await self.flush()
        written: list[list[str] | None] = []
        abandoned = threading.Event()

        def _builder(current: str | None) -> str | None:
            # Both run in the worker, AFTER the lock — which may have waited on
            # another session for up to its deadline (round 2, R3).
            if abandoned.is_set():
                raise _EditAbandoned  # the caller was cancelled: write nothing
            if scope == "project":
                self._assert_project_trusted_for_write()
            if current is None and not may_create:
                raise SettingsFileError(
                    f"{self._scope_label(scope)} does not exist now; creating it puts this "
                    "folder under project trust and needs a confirmation"
                )
            data = self._parse_scope_text(scope, current)
            raw = self._list_under(scope, data, key)
            old: list[str] | None
            if raw is None:
                old = None if nullable else []
            elif isinstance(raw, list) and all(isinstance(e, str) for e in raw):
                old = list(raw)
            else:
                raise SettingsFileError(
                    f'"{key}" in {self._scope_label(scope)} is not a list of strings; '
                    "fix it by hand before saving here"
                )
            result = fn(list(old) if old is not None else None)  # pyright: ignore[reportArgumentType]
            new = list(result) if result is not None else ([] if not nullable else None)
            written.append(new)
            if new == old:
                # Unchanged — also over a legacy ``skills`` object, which is left
                # as it is rather than migrated by a save that changed nothing (V3).
                return None
            if isinstance(data.get(key), dict):
                # The legacy skills object: keep its enableSkillCommands at the
                # top level, as the migration does, before the array replaces it.
                enable = data[key].get("enableSkillCommands")
                if enable is not None and data.get("enableSkillCommands") is None:
                    data["enableSkillCommands"] = enable
            if new or (nullable and new is not None):
                data[key] = new
            else:
                data.pop(key, None)
            return json.dumps(data, indent=2, ensure_ascii=False)

        def _commit() -> list[str]:
            new = written[-1] if written else []
            py_field = SETTINGS_JSON_TO_PY.get(key, key)
            target = self._global_settings if scope == "global" else self._project_settings
            if hasattr(target, py_field):
                kept = new is not None and (bool(new) or nullable)
                setattr(target, py_field, list(new) if kept and new is not None else None)
            modified = (
                self._modified_fields if scope == "global" else self._modified_project_fields
            )
            modified.discard(py_field)
            self._note_write(scope, py_field)
            self._settings = deep_merge_settings(self._global_settings, self._project_settings)
            return list(new) if new is not None else []

        def _late(work: asyncio.Future[None]) -> None:
            if not work.cancelled() and work.exception() is None and written:
                _commit()

        async with self._async_locks.for_scope(scope):
            if scope == "project":
                self._assert_project_trusted_for_write()
            # Off the event loop (V6): the lock may wait on another session.
            work = asyncio.ensure_future(asyncio.to_thread(self._transact, scope, _builder))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                # Round 2 (R3): a thread cannot be stopped. A builder that has not
                # run yet writes nothing; one that already ran has written, and
                # the memory takes that list when the thread ends, so the two
                # agree either way.
                abandoned.set()
                work.add_done_callback(_late)
                raise
        return _commit()

    # === Write enqueue helpers ===

    def _enqueue_write(self, scope: SettingsScope) -> None:
        """Pi parity: ``settings-manager.ts:474-483`` ``enqueueWrite``.

        Snapshot the modification tracking sets + the in-memory
        settings, then schedule a write task. The task acquires the
        per-scope async lock to serialize same-loop writes, runs
        :meth:`_persist_scoped_settings` (which itself acquires the
        cross-process flock inside ``storage.with_lock``), and clears
        the per-scope tracking on success.
        """

        if scope == "global":
            if self._global_load_error is not None:
                # Pi parity (`:527-529`): skip enqueue when global load
                # errored — the in-memory state is not safe to overwrite
                # the on-disk corrupted file.
                return
            snapshot_settings = copy.deepcopy(self._global_settings)
            modified_fields = set(self._modified_fields)
            modified_nested = {
                k: set(v) for k, v in self._modified_nested_fields.items()
            }
        else:
            if self._project_load_error is not None:
                return
            snapshot_settings = copy.deepcopy(self._project_settings)
            modified_fields = set(self._modified_project_fields)
            modified_nested = {
                k: set(v)
                for k, v in self._modified_project_nested_fields.items()
            }

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop (a synchronous caller / unit test): _save()
            # has ALREADY refreshed the in-memory merged view, and async disk I/O
            # needs a running loop + ``flush()`` to complete — so there is nothing
            # to schedule. Returning here keeps setters SAFE to call synchronously;
            # otherwise ``asyncio.ensure_future`` falls back to the deprecated
            # ``get_event_loop()`` and raises "Event loop is closed" when a prior
            # task closed the thread's loop. Production setters always run inside
            # the TUI event loop, so this path is test-only.
            return
        task = loop.create_task(
            self._write_task(
                scope, snapshot_settings, modified_fields, modified_nested
            )
        )
        self._pending_writes.add(task)
        task.add_done_callback(self._pending_writes.discard)

    async def _write_task(
        self,
        scope: SettingsScope,
        snapshot_settings: Settings,
        modified_fields: set[str],
        modified_nested_fields: dict[str, set[str]],
    ) -> None:
        async with self._async_locks.for_scope(scope):
            try:
                if scope == "project":
                    # pi ``enqueueWrite`` (@ b223082bb :683-694) asserts INSIDE the queued
                    # task too: a write queued while trusted and run after
                    # ``set_project_trusted(False)`` is refused, recorded.
                    self._assert_project_trusted_for_write()
                # #511 (V6): off the event loop — the transaction's lock may
                # wait (up to its deadline) on another session.
                await asyncio.to_thread(
                    self._persist_scoped_settings,
                    scope,
                    snapshot_settings,
                    modified_fields,
                    modified_nested_fields,
                )
                self._clear_modified_scope(scope)
            except asyncio.CancelledError:
                # Round 2 (R3): since V6 this awaits a thread, so it can be
                # cancelled mid-write; that is not a settings error. The fields
                # stay marked modified, so the next write carries them again.
                raise
            except BaseException as exc:  # noqa: BLE001 — Pi parity
                self._record_error(scope, exc)

    def _persist_scoped_settings(
        self,
        scope: SettingsScope,
        snapshot_settings: Settings,
        modified_fields: set[str],
        modified_nested_fields: dict[str, set[str]],
    ) -> None:
        """Pi parity: ``settings-manager.ts:493-522`` ``persistScopedSettings``.

        Read existing on-disk JSON -> migrate -> shallow override modified
        top-level fields -> per-key merge for modified nested fields ->
        write atomic.
        """

        def _builder(current: str | None) -> str | None:
            # #511 (Codex X1): parse STRICTLY. This used to read a malformed file
            # as ``{}`` and write the snapshot over it — dropping every key the
            # snapshot did not carry — and the write ``edit_list`` drains ahead
            # of its own strict transaction is this one. Raising here leaves the
            # file untouched and records the error (``_write_task``).
            current_dict = SettingsManager.migrate_settings(
                self._parse_scope_text(scope, current)
            )

            merged: dict[str, Any] = dict(current_dict)
            for py_field in modified_fields:
                json_key = SETTINGS_PY_TO_JSON.get(py_field, py_field)
                value = getattr(snapshot_settings, py_field, None)
                if (
                    py_field in modified_nested_fields
                    and value is not None
                    and (is_dataclass(value) or isinstance(value, dict))
                ):
                    nested_modified = modified_nested_fields[py_field]
                    py_to_json = NESTED_PY_TO_JSON.get(
                        type(value).__name__, {}
                    )
                    # Read base nested dict from current file (preserves
                    # unmodified sibling keys per Pi `:507-510`).
                    base_nested = current_dict.get(json_key) or {}
                    if not isinstance(base_nested, dict):
                        base_nested = {}
                    merged_nested: dict[str, Any] = dict(base_nested)
                    for nested_py_key in nested_modified:
                        if _is_dotted_dict_key(value, nested_py_key):
                            # #947 — one key two levels down a raw dict
                            # (``backgroundJobs.limits.<kind>``): merged into
                            # the object as the FILE holds it now.
                            _merge_dotted_key(merged_nested, value, nested_py_key)
                            continue
                        nested_json_key = py_to_json.get(
                            nested_py_key, nested_py_key
                        )
                        in_memory_val = value.get(nested_py_key) if isinstance(value, dict) else getattr(value, nested_py_key, None)
                        if in_memory_val is None:
                            # Defensive only — Aelix nested setters are
                            # typed to non-optional scalars (bool/int/
                            # str/float) so this branch is unreachable
                            # via the public surface today. Pi serializes
                            # ``undefined`` as a missing JSON key; we
                            # mirror that semantic via ``pop`` so a
                            # future ``set_x(None)`` would behave
                            # identically. See W5 MAJOR-1 fold-in.
                            merged_nested.pop(nested_json_key, None)
                        elif isinstance(in_memory_val, ProviderRetrySettings):
                            merged_nested[nested_json_key] = (
                                _nested_to_json_dict(in_memory_val)
                            )
                        else:
                            merged_nested[nested_json_key] = in_memory_val
                    merged[json_key] = merged_nested
                else:
                    # Top-level non-nested field — shallow override.
                    if value is None:
                        merged.pop(json_key, None)
                    elif py_field == "packages":
                        merged[json_key] = [
                            _package_to_json(p) for p in value
                        ]
                    elif py_field == "extension_sources":
                        merged[json_key] = [
                            _ext_source_to_json(s) for s in value
                        ]
                    elif is_dataclass(value):
                        merged[json_key] = _nested_to_json_dict(value)
                    elif isinstance(value, list):
                        merged[json_key] = list(value)
                    else:
                        merged[json_key] = value

            return json.dumps(merged, indent=2, ensure_ascii=False)

        # #511 (ADR-0279 D4): the cross-process transaction, not the inode lock —
        # a setter's write and a panel's edit then serialise between sessions,
        # and an unreadable file raises (recorded) instead of reading as empty.
        self._transact(scope, _builder)

    def _save(self) -> None:
        """Pi parity: ``settings-manager.ts:524-538`` ``save``.

        Refresh merged view + enqueue a global write.
        """

        self._settings = deep_merge_settings(
            self._global_settings, self._project_settings
        )
        self._enqueue_write("global")

    def _save_project_settings(self, settings: Settings) -> None:
        """Pi parity: ``settings-manager.ts:540-554`` ``saveProjectSettings``."""

        self._assert_project_trusted_for_write()
        self._project_settings = copy.deepcopy(settings)
        self._settings = deep_merge_settings(
            self._global_settings, self._project_settings
        )
        self._enqueue_write("project")

    # =====================================================================
    # === ~80 GETTERS / SETTERS (Pi parity `:566-1066`) ====================
    # =====================================================================

    # --- lastChangelogVersion (Pi `:566-574`) ---
    def get_last_changelog_version(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getLastChangelogVersion`` (line 566-568)."""

        return self._settings.last_changelog_version

    def set_last_changelog_version(self, version: str) -> None:
        """Pi parity: ``settings-manager.ts::setLastChangelogVersion`` (line 570-574)."""

        self._global_settings.last_changelog_version = version
        self._mark_modified("last_changelog_version")
        self._save()

    # --- checkForUpdates (AELIX-ORIGINAL; pi uses PI_SKIP_VERSION_CHECK) ---
    def get_check_for_updates(self) -> bool:
        """Whether the launch path may look for a newer release.

        DEFAULTS ON. Opt-in was considered and rejected on the merits: a user
        who never finds the setting never learns the next beta exists, which is
        the entire problem the check was added to solve. It is disclosed in both
        READMEs, gated by ``--offline`` / ``PI_OFFLINE``, and switchable here.
        """

        value = self._settings.check_for_updates
        return True if value is None else bool(value)

    def set_check_for_updates(self, enabled: bool) -> None:
        """Persist the update-check switch (global scope)."""

        self._global_settings.check_for_updates = bool(enabled)
        self._mark_modified("check_for_updates")
        self._save()

    # --- respectGitignore (AELIX-ORIGINAL, #238; pi has no such setting) ---
    def get_respect_gitignore(self) -> bool:
        """Whether the ``@`` file menu skips files the ignore files hide. Default: True.

        Consumed by ``tui/shell.py``'s completer wiring, which hands this read to
        :class:`FileMentionCompleter` and calls it on EVERY enumeration, so a
        ``/settings`` flip is live (the tree cache is keyed by the flag).

        GLOBAL cell only, never the merged ``self._settings`` — NOT the
        self-elevation argument of :meth:`get_features_agents` (nothing is granted
        here; the menu inserts a path string), but honesty of the row: under
        write-global/read-merged a project ``.aelix/settings.json`` carrying this
        key makes the toggle a no-op on screen. Measured on ``check_for_updates``,
        which has that shape: with a project override of ``False``,
        ``set_check_for_updates(True)`` leaves the getter ``False``, so
        ``/settings`` prints "→ on" and redraws "off".

        Read on the COMPLETER WORKER THREAD (the sync generator is collected in
        one executor job — measured, the read landed on ``asyncio_0``,
        never ``MainThread``) while ``_open_settings`` writes from the loop
        thread. Benign for any candidate body, because ``reload()`` REBINDS
        ``self._global_settings`` rather than mutating it, so a reader gets an old
        or a new object, never a torn one (200 concurrent read/flip rounds, no
        error). What this pins is therefore COST, not safety: one attribute load,
        never ``get_global_settings()``/``get_settings()``, which ``deepcopy`` the
        whole 44-field tree — 8.67 µs against 0.018 µs, once per keystroke.
        """

        value = self._global_settings.respect_gitignore
        return True if value is None else bool(value)

    def set_respect_gitignore(self, enabled: bool) -> None:
        """Persist the ``@``-menu ignore switch (GLOBAL scope).

        Global-only for the same reason the getter is: a setting the getter
        refuses to read from the project scope must never be written there.
        ``_save()`` only ENQUEUES — the caller must ``await flush()``
        (``_open_settings`` does).
        """

        self._global_settings.respect_gitignore = bool(enabled)
        self._mark_modified("respect_gitignore")
        self._save()

    # --- checkModelCatalog (AELIX-ORIGINAL, #609; pi has no such switch) ---
    def get_check_model_catalog(self) -> bool:
        """Whether the published model catalog is checked at its automatic triggers.

        DEFAULTS ON: pi's triggers (start-up, the model pickers, a ``/model``
        miss, ``/login``), the owner's choice of 2026-10-19 (ADR-0264 §7). Off,
        only ``aelix update --models`` checks, and a withdrawal reaches this
        machine only when that runs (ADR-0264 §10, #609). The cache is used
        either way. GLOBAL cell only, as :meth:`get_respect_gitignore` reads: a
        project ``.aelix/settings.json`` neither turns it on nor off, so the
        ``/settings`` row always shows what it changes. Read at each trigger, so
        a flip applies from the next check.
        """

        value = self._global_settings.check_model_catalog
        return True if value is None else bool(value)

    def set_check_model_catalog(self, enabled: bool) -> None:
        """Persist the automatic model catalog check switch (GLOBAL scope)."""

        self._global_settings.check_model_catalog = bool(enabled)
        self._mark_modified("check_model_catalog")
        self._save()

    # --- sessionDir (Pi `:576-588`) ---
    def get_session_dir(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getSessionDir`` (line 576-588).

        Expands ``~`` and ``~/`` prefix; returns the raw value otherwise.
        """

        session_dir = self._settings.session_dir
        if not session_dir:
            return session_dir
        if session_dir == "~":
            return str(Path.home())
        if session_dir.startswith("~/"):
            return str(Path.home() / session_dir[2:])
        return session_dir

    # --- defaultProvider / defaultModel (Pi `:590-616`) ---
    def get_default_provider(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getDefaultProvider`` (line 590-592)."""

        return self._settings.default_provider

    def get_default_model(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getDefaultModel`` (line 594-596)."""

        return self._settings.default_model

    def set_default_provider(self, provider: str) -> None:
        """Pi parity: ``settings-manager.ts::setDefaultProvider`` (line 598-602)."""

        self._global_settings.default_provider = provider
        self._mark_modified("default_provider")
        self._save()

    def set_default_model(self, model_id: str) -> None:
        """Pi parity: ``settings-manager.ts::setDefaultModel`` (line 604-608)."""

        self._global_settings.default_model = model_id
        self._mark_modified("default_model")
        self._save()

    def set_default_model_and_provider(
        self, provider: str, model_id: str
    ) -> None:
        """Pi parity: ``settings-manager.ts::setDefaultModelAndProvider`` (line 610-616)."""

        self._global_settings.default_provider = provider
        self._global_settings.default_model = model_id
        self._mark_modified("default_provider")
        self._mark_modified("default_model")
        self._save()

    # --- steeringMode (Pi `:618-626`) ---
    def get_steering_mode(self) -> SteeringMode:
        """Pi parity: ``settings-manager.ts::getSteeringMode`` (line 618-620)."""

        return self._settings.steering_mode or "one-at-a-time"

    def set_steering_mode(self, mode: SteeringMode) -> None:
        """Pi parity: ``settings-manager.ts::setSteeringMode`` (line 622-626)."""

        self._global_settings.steering_mode = mode
        self._mark_modified("steering_mode")
        self._save()

    # --- followUpMode (Pi `:628-636`) ---
    def get_follow_up_mode(self) -> FollowUpMode:
        """Pi parity: ``settings-manager.ts::getFollowUpMode`` (line 628-630)."""

        return self._settings.follow_up_mode or "one-at-a-time"

    def set_follow_up_mode(self, mode: FollowUpMode) -> None:
        """Pi parity: ``settings-manager.ts::setFollowUpMode`` (line 632-636)."""

        self._global_settings.follow_up_mode = mode
        self._mark_modified("follow_up_mode")
        self._save()

    # --- theme (Pi `:638-646`) ---
    def get_theme(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getTheme`` (line 638-640)."""

        return self._settings.theme

    def set_theme(self, theme: str) -> None:
        """Pi parity: ``settings-manager.ts::setTheme`` (line 642-646)."""

        self._global_settings.theme = theme
        self._mark_modified("theme")
        self._save()

    # --- defaultThinkingLevel (Pi `:648-656`) ---
    def get_default_thinking_level(self) -> ThinkingLevel | None:
        """Pi parity: ``settings-manager.ts::getDefaultThinkingLevel`` (line 648-650).

        Returns :data:`None` if unset. Pi getter has no default — callers
        layering ``DEFAULT_THINKING_LEVEL = "medium"`` apply it
        themselves (per Pi `defaults.ts`).
        """

        return self._settings.default_thinking_level

    def set_default_thinking_level(self, level: ThinkingLevel) -> None:
        """Pi parity: ``settings-manager.ts::setDefaultThinkingLevel`` (line 652-656)."""

        self._global_settings.default_thinking_level = level
        self._mark_modified("default_thinking_level")
        self._save()

    # --- transport (Pi `:658-666`) ---
    def get_transport(self) -> TransportSetting:
        """Pi parity: ``settings-manager.ts::getTransport`` (line 658-660). Default: "auto"."""

        return self._settings.transport or "auto"

    def set_transport(self, transport: TransportSetting) -> None:
        """Pi parity: ``settings-manager.ts::setTransport`` (line 662-666)."""

        self._global_settings.transport = transport
        self._mark_modified("transport")
        self._save()

    # --- defaultProjectTrust (Pi `:884-892`) — issue #5 ---
    def get_default_project_trust(self) -> DefaultProjectTrust:
        """Pi parity: ``settings-manager.ts::getDefaultProjectTrust`` (884-887). Default: "ask".

        SECURITY (issue #5): reads the GLOBAL scope ONLY (``self._global_settings``),
        NOT the merged ``self._settings`` that every other getter uses. The trust
        decision this setting feeds is taken BEFORE the project scope is read (the
        CLI builds the manager untrusted and calls :meth:`set_project_trusted`
        after deciding — #369), and even a TRUSTED project must not choose the
        default for every other directory: a merged read would let a repo set
        ``defaultProjectTrust: "always"`` and SELF-ELEVATE. pi makes this a
        global-only setting for exactly this reason. (Before #369 the project
        scope was loaded ungated, which made this the only barrier.)

        PRECONDITION (ADR-0203). This protects against a repo's
        ``.aelix/settings.json``. It protects against a repo's ``.env`` only
        because ``cli/runtime_bootstrap.py`` ``load_dotenv`` refuses
        ``AELIX_SETTINGS_PATH`` / ``AELIX_CODING_AGENT_DIR`` / ``XDG_CONFIG_HOME``
        / ``HOME`` — see ``_DOTENV_LOCKED``. A global-scope-only READ is worthless
        if the repo gets to choose the FILE, and before that fix it did: a ``.env``
        pointing ``AELIX_SETTINGS_PATH`` at a repo file was measured self-elevating
        an untrusted directory end-to-end. If you ever make those names settable
        from ``.env``, this docstring becomes false again.
        """

        return self._global_settings.default_project_trust or "ask"

    def set_default_project_trust(self, value: DefaultProjectTrust) -> None:
        """Pi parity: ``settings-manager.ts::setDefaultProjectTrust`` (889-892).

        Global-scope only (pi ``:96`` — "global setting only"); writes
        ``_global_settings`` like every other setter.
        """

        self._global_settings.default_project_trust = value
        self._mark_modified("default_project_trust")
        self._save()

    # --- features.agents (aelix-original, ADR-0197) ---
    def get_features_agents(self) -> bool:
        """Agent-delegation kill switch. Default: ``False`` through Phase 3.

        Gates the ``agent`` tool and ``/agents run`` — i.e. whether this process
        is willing to spawn a second aelix process at all.

        SECURITY: reads the GLOBAL scope ONLY (``self._global_settings``), never
        the merged ``self._settings`` that every other getter uses. Since #369
        project settings follow project trust, so an untrusted repo's file is
        not read at all; global-only stays as defence in depth, because a
        TRUSTED repo must not switch delegation ON by shipping
        ``.aelix/settings.json`` either — the same self-elevation defeat, and
        the same fix, as :meth:`get_default_project_trust`.

        PRECONDITION (ADR-0203). "A cloned repo cannot switch delegation ON" is
        true of ``.aelix/settings.json`` unconditionally, and of a repo ``.env``
        only because ``cli/runtime_bootstrap.py`` ``load_dotenv`` refuses the
        four names in ``_DOTENV_LOCKED`` that decide WHERE the global settings
        file is. That was measured: a ``.env`` setting ``AELIX_SETTINGS_PATH``
        (or ``AELIX_CODING_AGENT_DIR``) made a repo-controlled file the global
        store, at which point every "global scope only" guarantee in this module
        is the repo's to write. The two halves must be maintained together.
        """

        features = self._global_settings.features
        if features is None or features.agents is None:
            return False
        return bool(features.agents)

    def get_background_jobs_settings(self) -> dict[str, Any]:
        """``backgroundJobs`` from the GLOBAL scope only (#722, ADR-0293; #778): bounds and the off switch.

        A copy of the raw ``{"limits": {...}, "maxTotal": ..., "enabled": ...}``
        object, or ``{}``. Validation is the reader's: ``jobs/admission.py`` reads
        the bounds at every reservation, ``jobs/activation.py`` ``enabled`` once at
        start (#778). Global only for the reason :meth:`get_features_agents` gives:
        a trusted repository must not raise its own limits, or turn background
        jobs off or on, by shipping ``.aelix/settings.json``. Read only while on.
        """

        value = self._global_settings.background_jobs
        if not isinstance(value, dict):
            return {}
        out: dict[str, Any] = {}
        limits = value.get("limits")
        if isinstance(limits, dict):
            out["limits"] = dict(limits)
        for key in {"maxTotal", "enabled"} & value.keys():
            out[key] = value[key]
        return out

    def set_background_jobs_limit(self, key: str, value: int | None) -> None:
        """Persist ``backgroundJobs.limits.<key>`` to the GLOBAL scope (#947); ``None`` removes it.

        Written as given: the range is the reader's (``jobs/admission.py``,
        which falls back to the kind's default on a value it refuses), and the
        caller that offers a row for it clamps before it writes. Global only,
        as :meth:`get_background_jobs_settings` reads. Only this key is
        written: the other limits and the rest of ``backgroundJobs`` stay as
        the FILE holds them when the write runs, so a change another process
        made meanwhile is kept. A key name with a ``.`` in it is refused: the
        write addresses the key by a dotted path.
        """

        if not key or "." in key:
            raise ValueError(f"not a background-jobs limit key: {key!r}")
        current = self._global_settings.background_jobs
        merged: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
        held = merged.get("limits")
        limits: dict[str, Any] = dict(held) if isinstance(held, dict) else {}
        if value is None:
            limits.pop(key, None)
        else:
            limits[key] = value
        merged["limits"] = limits
        self._global_settings.background_jobs = merged
        # ``limits.<key>``, not ``limits``: the write then sets this one key in
        # the ``limits`` object the file holds at that moment
        # (:func:`_merge_dotted_key`). Marking ``limits`` replaced the whole
        # object with this process's copy of it, and a ``limits.bash`` another
        # process had changed since this one read the file went back.
        self._mark_modified("background_jobs", f"limits.{key}")
        self._save()

    # --- delegation (aelix-original, #947, ADR-0325) ---
    def get_delegation_settings(self) -> dict[str, Any]:
        """``delegation`` from the GLOBAL scope only (#947): a copy of the raw object, or ``{}``.

        Validation is the reader's (``aelix_agents/limits.py``, at every
        delegation). Global only for the reason :meth:`get_features_agents`
        gives: a trusted repository must not raise how many agents its own
        instructions can start by shipping ``.aelix/settings.json``.
        """

        value = self._global_settings.delegation
        return dict(value) if isinstance(value, dict) else {}

    def set_delegation_limit(self, key: str, value: int | None) -> None:
        """Persist ``delegation.<key>`` to the GLOBAL scope (#947); ``None`` removes it.

        Written as given, like :meth:`set_background_jobs_limit`. The caller
        must ``await`` :meth:`flush` (see :meth:`set_features_agents`).
        """

        current = self._global_settings.delegation
        merged: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
        self._global_settings.delegation = merged
        self._mark_modified("delegation", key)
        self._save()

    def set_features_agents(self, enabled: bool) -> None:
        """Persist the agent-delegation kill switch to the GLOBAL scope.

        Global-scope only, mirroring :meth:`set_default_project_trust`: a
        setting the getter refuses to read from the project scope must never be
        written there either.

        NOTE: :meth:`_save` only ENQUEUES the write (``:689`` ``_enqueue_write``
        returns silently with no running loop), so a caller that sets and then
        exits MUST ``await`` :meth:`flush`.
        """

        if self._global_settings.features is None:
            self._global_settings.features = FeaturesSettings()
        self._global_settings.features.agents = enabled
        self._mark_modified("features", "agents")
        self._save()

    # --- compaction (Pi `:668-695`) ---
    def get_compaction_enabled(self) -> bool:
        """Pi parity: ``settings-manager.ts::getCompactionEnabled`` (line 668-670). Default: True."""

        comp = self._settings.compaction
        if comp is None or comp.enabled is None:
            return True
        return comp.enabled

    def set_compaction_enabled(self, enabled: bool) -> None:
        """Pi parity: ``setCompactionEnabled`` (:672-679); a non-object ``compaction`` is replaced (#469)."""

        if not isinstance(self._global_settings.compaction, CompactionSettings):  # None, true, "off", []
            self._global_settings.compaction = CompactionSettings()
        self._global_settings.compaction.enabled = enabled
        self._mark_modified("compaction", "enabled")
        self._save()

    def get_compaction_reserve_tokens(self) -> int:
        """Pi parity: ``settings-manager.ts::getCompactionReserveTokens`` (line 681-683). Default: 16384."""

        comp = self._settings.compaction
        if comp is None or comp.reserve_tokens is None:
            return 16384
        return comp.reserve_tokens

    def get_compaction_keep_recent_tokens(self) -> int:
        """Pi parity: ``settings-manager.ts::getCompactionKeepRecentTokens`` (line 685-687). Default: 20000."""

        comp = self._settings.compaction
        if comp is None or comp.keep_recent_tokens is None:
            return 20000
        return comp.keep_recent_tokens

    def get_compaction_settings(self) -> dict[str, Any]:
        """Pi parity: ``settings-manager.ts::getCompactionSettings`` (line 689-695)."""

        return {
            "enabled": self.get_compaction_enabled(),
            "reserveTokens": self.get_compaction_reserve_tokens(),
            "keepRecentTokens": self.get_compaction_keep_recent_tokens(),
        }

    # --- branchSummary (Pi `:697-706`) ---
    def get_branch_summary_settings(self) -> dict[str, Any]:
        """Pi parity: ``settings-manager.ts::getBranchSummarySettings`` (line 697-702)."""

        bs = self._settings.branch_summary
        reserve = (
            bs.reserve_tokens if bs is not None and bs.reserve_tokens is not None else 16384
        )
        skip = (
            bs.skip_prompt if bs is not None and bs.skip_prompt is not None else False
        )
        return {"reserveTokens": reserve, "skipPrompt": skip}

    def get_branch_summary_skip_prompt(self) -> bool:
        """Pi parity: ``settings-manager.ts::getBranchSummarySkipPrompt`` (line 704-706). Default: False."""

        bs = self._settings.branch_summary
        if bs is None or bs.skip_prompt is None:
            return False
        return bs.skip_prompt

    # --- retry (Pi `:708-735`) ---
    def get_retry_enabled(self) -> bool:
        """Pi parity: ``settings-manager.ts::getRetryEnabled`` (line 708-710). Default: True."""

        r = self._settings.retry
        if r is None or r.enabled is None:
            return True
        return r.enabled

    def set_retry_enabled(self, enabled: bool) -> None:
        """Pi parity: ``setRetryEnabled`` (:712-719); a non-object ``retry`` is replaced (#408)."""

        if not isinstance(self._global_settings.retry, RetrySettings):  # None, true, "off", []
            self._global_settings.retry = RetrySettings()
        self._global_settings.retry.enabled = enabled
        self._mark_modified("retry", "enabled")
        self._save()

    def get_retry_settings(self) -> dict[str, Any]:
        """Pi parity: ``getRetrySettings`` (``:721-727``; ``maxAgentDelayMs`` @ 3daa20280, #408)."""

        r = self._settings.retry
        cap = r.max_agent_delay_ms if r is not None else None
        return {
            "enabled": self.get_retry_enabled(),
            "maxRetries": r.max_retries if r is not None and r.max_retries is not None else 3,
            "baseDelayMs": (
                r.base_delay_ms if r is not None and r.base_delay_ms is not None else 2000
            ),
            "maxAgentDelayMs": cap if cap is not None else 60000,
        }

    def get_provider_retry_settings(self) -> dict[str, Any]:
        """Pi parity: ``settings-manager.ts::getProviderRetrySettings`` (line 729-735). max_retry_delay_ms default: 60000."""

        r = self._settings.retry
        prov = r.provider if r is not None else None
        return {
            "timeoutMs": prov.timeout_ms if prov is not None else None,
            "maxRetries": prov.max_retries if prov is not None else None,
            "maxRetryDelayMs": (
                prov.max_retry_delay_ms
                if prov is not None and prov.max_retry_delay_ms is not None
                else 60000
            ),
        }

    # --- hideThinkingBlock (Pi `:737-745`) ---
    def get_hide_thinking_block(self) -> bool:
        """Pi parity: ``settings-manager.ts::getHideThinkingBlock`` (line 737-739). Default: False."""

        v = self._settings.hide_thinking_block
        return False if v is None else v

    def set_hide_thinking_block(self, hide: bool) -> None:
        """Pi parity: ``settings-manager.ts::setHideThinkingBlock`` (line 741-745)."""

        self._global_settings.hide_thinking_block = hide
        self._mark_modified("hide_thinking_block")
        self._save()

    def get_completed_thinking_display(self) -> CompletedThinkingDisplay:
        """Return the TUI display preference for completed thinking blocks."""
        if self._settings.completed_thinking_display == "collapsed":
            return "collapsed"
        return "full"

    def set_completed_thinking_display(self, display: CompletedThinkingDisplay) -> None:
        """Save the TUI display preference in global settings."""
        self._global_settings.completed_thinking_display = display
        self._mark_modified("completed_thinking_display")
        self._save()

    # --- resumeTranscript (Aelix-original, #951 / ADR-0328, TUI display) ---
    def get_resume_transcript(self) -> ResumeTranscript:
        """What a resumed session paints: ``"recent"`` (default) or ``"all"``.

        Any other stored value reads as the default, as
        :meth:`get_completed_thinking_display` reads its own.
        """

        if self._settings.resume_transcript == "all":
            return "all"
        return "recent"

    def set_resume_transcript(self, value: ResumeTranscript) -> None:
        """Persist what a resumed session paints (GLOBAL scope)."""

        self._global_settings.resume_transcript = value
        self._mark_modified("resume_transcript")
        self._save()

    # --- hideCompactionSummary (Aelix-original, TUI display gate) ---
    def get_hide_compaction_summary(self) -> bool:
        """Aelix-original: hide the post-compaction summary from the transcript.

        Default: ``False`` (summary visible — prior behavior). Gates DISPLAY
        only; the summary always remains in the LLM context.
        """

        v = self._settings.hide_compaction_summary
        return False if v is None else v

    def set_hide_compaction_summary(self, hide: bool) -> None:
        """Aelix-original: persist the compaction-summary DISPLAY gate (GLOBAL)."""

        self._global_settings.hide_compaction_summary = hide
        self._mark_modified("hide_compaction_summary")
        self._save()

    # --- shellPath (Pi `:747-755`) ---
    def get_shell_path(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getShellPath`` (line 747-749)."""

        return self._settings.shell_path

    def set_shell_path(self, path: str | None) -> None:
        """Pi parity: ``settings-manager.ts::setShellPath`` (line 751-755)."""

        self._global_settings.shell_path = path
        self._mark_modified("shell_path")
        self._save()

    # --- backgroundJobs.enabled (aelix-original, #778) ---
    # The rest of ``backgroundJobs`` is :meth:`get_background_jobs_settings`.
    def get_background_jobs_enabled(self) -> bool:
        """``backgroundJobs.enabled`` from the GLOBAL scope only (#778). Default: ``True``.

        A value that is not a bool counts as ``True``; the one warning about it
        is ``jobs/activation.py``'s, which reads this once at start.
        """

        value = self.get_background_jobs_settings().get("enabled", True)
        return value if isinstance(value, bool) else True

    def set_background_jobs_enabled(self, enabled: bool) -> None:
        """Persist ``backgroundJobs.enabled`` to the GLOBAL scope (#778); read at the next launch.

        Global only, as :meth:`set_features_agents` is, and like it a nested write:
        only ``enabled`` is written, over ``backgroundJobs`` as the file holds it
        then, so a limit another writer changed meanwhile stays.
        """

        current = self._global_settings.background_jobs
        self._global_settings.background_jobs = {
            **(current if isinstance(current, dict) else {}),
            "enabled": enabled,
        }
        self._mark_modified("background_jobs", "enabled")
        self._save()

    # --- quietStartup (Pi `:757-765`) ---
    def get_quiet_startup(self) -> bool:
        """Pi parity: ``settings-manager.ts::getQuietStartup`` (line 757-759). Default: False."""

        v = self._settings.quiet_startup
        return False if v is None else v

    def set_quiet_startup(self, quiet: bool) -> None:
        """Pi parity: ``settings-manager.ts::setQuietStartup`` (line 761-765)."""

        self._global_settings.quiet_startup = quiet
        self._mark_modified("quiet_startup")
        self._save()

    # --- shellCommandPrefix (Pi `:767-775`) ---
    def get_shell_command_prefix(self) -> str | None:
        """Pi parity: ``settings-manager.ts::getShellCommandPrefix`` (line 767-769)."""

        return self._settings.shell_command_prefix

    def set_shell_command_prefix(self, prefix: str | None) -> None:
        """Pi parity: ``settings-manager.ts::setShellCommandPrefix`` (line 771-775)."""

        self._global_settings.shell_command_prefix = prefix
        self._mark_modified("shell_command_prefix")
        self._save()

    # --- npmCommand (Pi `:777-785`) ---
    def get_npm_command(self) -> list[str] | None:
        """Pi parity: ``settings-manager.ts::getNpmCommand`` (line 777-779). Returns defensive copy."""

        v = self._settings.npm_command
        return list(v) if v is not None else None

    def set_npm_command(self, command: list[str] | None) -> None:
        """Pi parity: ``settings-manager.ts::setNpmCommand`` (line 781-785)."""

        self._global_settings.npm_command = (
            list(command) if command is not None else None
        )
        self._mark_modified("npm_command")
        self._save()

    # --- collapseChangelog (Pi `:787-795`) ---
    def get_collapse_changelog(self) -> bool:
        """Pi parity: ``settings-manager.ts::getCollapseChangelog`` (line 787-789). Default: False."""

        v = self._settings.collapse_changelog
        return False if v is None else v

    def set_collapse_changelog(self, collapse: bool) -> None:
        """Pi parity: ``settings-manager.ts::setCollapseChangelog`` (line 791-795)."""

        self._global_settings.collapse_changelog = collapse
        self._mark_modified("collapse_changelog")
        self._save()

    # --- enableInstallTelemetry (Pi `:797-805`) — DELIBERATE NON-PARITY ---
    # Not ported (#111 B-2). Aelix ships no telemetry sink, so the accessor
    # pair had zero production callers and existed only to mirror Pi's schema.
    # A settings.json carrying ``enableInstallTelemetry`` still loads: the key
    # is an unknown key, dropped on read and preserved on disk on write.

    # --- packages (Pi `:807-822`) ---
    def get_packages(self) -> list[PackageSource]:
        """Pi parity: ``settings-manager.ts::getPackages`` (line 807-809). Returns defensive copy."""

        return list(self._settings.packages or [])

    def set_packages(self, packages: list[PackageSource]) -> None:
        """Pi parity: ``settings-manager.ts::setPackages`` (line 811-815)."""

        self._global_settings.packages = list(packages)
        self._mark_modified("packages")
        self._save()

    def set_project_packages(self, packages: list[PackageSource]) -> None:
        """Pi parity: ``settings-manager.ts::setProjectPackages`` (line 817-822)."""

        self._assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self._project_settings)
        project_settings.packages = list(packages)
        self._mark_project_modified("packages")
        self._save_project_settings(project_settings)

    # --- extensionSources (Aelix-original, #32-A / ADR-0186) ---
    # GLOBAL-scope only (user-level install sources), mirroring the
    # ``enabled_models`` get/set shape — no Pi oracle (pi has no such field;
    # its ``packages`` is a different npm model). The domain logic (classify,
    # dedupe, name-resolution) lives in the coding-agent CLI; this manager just
    # persists the raw list, keeping the aelix-ai settings layer thin.
    def get_extension_sources(self) -> list[ExtensionSourceObject]:
        """Return the registered extension install sources (defensive copy).

        Reads the GLOBAL scope only (#369), as the comment above always said:
        the merged read let a project ``.aelix/settings.json`` list an index
        that ``aelix extension source add`` then wrote into the user's global
        file, and that ``install`` folds into pip's ``--index-url``. Global-only
        holds whatever the project's trust (a TRUSTED project must not register
        a user-level install source either) — the :meth:`get_features_agents`
        precedent.
        """

        return list(self._global_settings.extension_sources or [])

    def set_extension_sources(
        self, sources: list[ExtensionSourceObject]
    ) -> None:
        """Replace the registered extension install sources (GLOBAL scope).

        Copies the ``enabled_models`` setter shape: assign the global slot,
        mark the field modified, enqueue a write. A caller in a do-and-exit
        context (the CLI) MUST ``await manager.flush()`` afterward — the write
        is scheduled on the event loop, not committed synchronously.
        """

        self._global_settings.extension_sources = list(sources)
        self._mark_modified("extension_sources")
        self._save()

    # --- suppressedDefaultCatalogs (Aelix-original, #76 / ADR-0192) ---
    # GLOBAL-scope only (a project must not opt a user out of the built-in
    # default catalog), mirroring the ``enabled_models`` / ``extension_sources``
    # get/set shape — no Pi oracle. Stores the normalized default-catalog URL
    # identities the user has suppressed via ``source remove``; the coding-agent
    # CLI owns the identity/tombstone logic, this manager just persists the list.
    def get_suppressed_default_catalogs(self) -> list[str]:
        """Return the suppressed default-catalog identities (defensive copy).

        GLOBAL scope only (#369), for the reason :meth:`get_extension_sources`
        gives: the merged read let a project opt the user out of the built-in
        catalog, which the comment above says it must not.
        """

        return list(self._global_settings.suppressed_default_catalogs or [])

    def set_suppressed_default_catalogs(self, identities: list[str]) -> None:
        """Replace the suppressed default-catalog identities (GLOBAL scope).

        Copies the ``enabled_models`` setter shape: assign the global slot, mark
        the field modified, enqueue a write. A caller in a do-and-exit context
        (the CLI) MUST ``await manager.flush()`` afterward — the write is
        scheduled on the event loop, not committed synchronously.
        """

        self._global_settings.suppressed_default_catalogs = list(identities)
        self._mark_modified("suppressed_default_catalogs")
        self._save()

    # --- extensions (Pi `:824-839`) ---
    def get_extension_paths(self) -> list[str]:
        """Pi parity: ``settings-manager.ts::getExtensionPaths`` (line 824-826). Returns defensive copy."""

        return _string_list(self._settings.extensions)

    def set_extension_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setExtensionPaths`` (line 828-832)."""

        self._global_settings.extensions = list(paths)
        self._mark_modified("extensions")
        self._save()

    def set_project_extension_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setProjectExtensionPaths`` (line 834-839)."""

        self._assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self._project_settings)
        project_settings.extensions = list(paths)
        self._mark_project_modified("extensions")
        self._save_project_settings(project_settings)

    # --- skills (Pi `:841-856`) ---
    def get_skill_paths(self) -> list[str]:
        """Pi parity: ``settings-manager.ts::getSkillPaths`` (line 841-843). Returns defensive copy."""

        return _string_list(self._settings.skills)

    def set_skill_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setSkillPaths`` (line 845-849)."""

        self._global_settings.skills = list(paths)
        self._mark_modified("skills")
        self._save()

    def set_project_skill_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setProjectSkillPaths`` (line 851-856)."""

        self._assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self._project_settings)
        project_settings.skills = list(paths)
        self._mark_project_modified("skills")
        self._save_project_settings(project_settings)

    # --- prompts (Pi `:858-873`) ---
    def get_prompt_template_paths(self) -> list[str]:
        """Pi parity: ``settings-manager.ts::getPromptTemplatePaths`` (line 858-860). Returns defensive copy."""

        return _string_list(self._settings.prompts)

    def set_prompt_template_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setPromptTemplatePaths`` (line 862-866)."""

        self._global_settings.prompts = list(paths)
        self._mark_modified("prompts")
        self._save()

    def set_project_prompt_template_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setProjectPromptTemplatePaths`` (line 868-873)."""

        self._assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self._project_settings)
        project_settings.prompts = list(paths)
        self._mark_project_modified("prompts")
        self._save_project_settings(project_settings)

    # --- themes (Pi `:875-890`) ---
    def get_theme_paths(self) -> list[str]:
        """Pi parity: ``settings-manager.ts::getThemePaths`` (line 875-877). Returns defensive copy."""

        return _string_list(self._settings.themes)

    def set_theme_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setThemePaths`` (line 879-883)."""

        self._global_settings.themes = list(paths)
        self._mark_modified("themes")
        self._save()

    def set_project_theme_paths(self, paths: list[str]) -> None:
        """Pi parity: ``settings-manager.ts::setProjectThemePaths`` (line 885-890)."""

        self._assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self._project_settings)
        project_settings.themes = list(paths)
        self._mark_project_modified("themes")
        self._save_project_settings(project_settings)

    # --- enableSkillCommands (Pi `:892-900`) ---
    def get_enable_skill_commands(self) -> bool:
        """Pi parity: ``settings-manager.ts::getEnableSkillCommands`` (line 892-894). Default: True."""

        v = self._settings.enable_skill_commands
        return True if v is None else v

    def set_enable_skill_commands(self, enabled: bool) -> None:
        """Pi parity: ``settings-manager.ts::setEnableSkillCommands`` (line 896-900)."""

        self._global_settings.enable_skill_commands = enabled
        self._mark_modified("enable_skill_commands")
        self._save()

    # --- thinkingBudgets (Pi `:902-904`) ---
    def get_thinking_budgets(self) -> ThinkingBudgetsSettings | None:
        """Pi parity: ``settings-manager.ts::getThinkingBudgets`` (line 902-904)."""

        return self._settings.thinking_budgets

    # --- terminal.showImages (Pi `:906-917`) ---
    def get_show_images(self) -> bool:
        """Pi parity: ``settings-manager.ts::getShowImages`` (line 906-908). Default: True."""

        t = self._settings.terminal
        if t is None or t.show_images is None:
            return True
        return t.show_images

    def set_show_images(self, show: bool) -> None:
        """Pi parity: ``settings-manager.ts::setShowImages`` (line 910-917)."""

        if self._global_settings.terminal is None:
            self._global_settings.terminal = TerminalSettings()
        self._global_settings.terminal.show_images = show
        self._mark_modified("terminal", "show_images")
        self._save()

    # --- terminal.imageWidthCells (Pi `:919-934`) ---
    def get_image_width_cells(self) -> int:
        """Pi parity: ``settings-manager.ts::getImageWidthCells`` (line 919-925).

        Default: 60. Clamps to ``[1, ∞)`` via ``max(1, floor(width))``.
        Returns 60 if value is non-numeric or non-finite.
        """

        t = self._settings.terminal
        if t is None:
            return 60
        width = t.image_width_cells
        if width is None or not isinstance(width, (int, float)):
            return 60
        if isinstance(width, float) and not math.isfinite(width):
            return 60
        return max(1, math.floor(width))

    def set_image_width_cells(self, width: int) -> None:
        """Pi parity: ``settings-manager.ts::setImageWidthCells`` (line 927-934). Clamps to ``[1, ∞)``."""

        if self._global_settings.terminal is None:
            self._global_settings.terminal = TerminalSettings()
        self._global_settings.terminal.image_width_cells = max(
            1, math.floor(width)
        )
        self._mark_modified("terminal", "image_width_cells")
        self._save()

    # --- terminal.clearOnShrink (Pi `:936-951`) ---
    def get_clear_on_shrink(self) -> bool:
        """Pi parity: ``settings-manager.ts::getClearOnShrink`` (line 936-942).

        Settings precedence: explicit value -> ``PI_CLEAR_ON_SHRINK == "1"``
        env var -> ``False``. Env var preserved verbatim from Pi (Aelix-
        retained per ADR-0091 — no ``AELIX_*`` rename in 6h₇b scope).
        """

        t = self._settings.terminal
        if t is not None and t.clear_on_shrink is not None:
            return t.clear_on_shrink
        return os.environ.get("PI_CLEAR_ON_SHRINK") == "1"

    def set_clear_on_shrink(self, enabled: bool) -> None:
        """Pi parity: ``settings-manager.ts::setClearOnShrink`` (line 944-951)."""

        if self._global_settings.terminal is None:
            self._global_settings.terminal = TerminalSettings()
        self._global_settings.terminal.clear_on_shrink = enabled
        self._mark_modified("terminal", "clear_on_shrink")
        self._save()

    # --- terminal.showTerminalProgress (Pi `:953-964`) ---
    def get_show_terminal_progress(self) -> bool:
        """Pi parity: ``settings-manager.ts::getShowTerminalProgress`` (line 953-955). Default: False."""

        t = self._settings.terminal
        if t is None or t.show_terminal_progress is None:
            return False
        return t.show_terminal_progress

    def set_show_terminal_progress(self, enabled: bool) -> None:
        """Pi parity: ``settings-manager.ts::setShowTerminalProgress`` (line 957-964)."""

        if self._global_settings.terminal is None:
            self._global_settings.terminal = TerminalSettings()
        self._global_settings.terminal.show_terminal_progress = enabled
        self._mark_modified("terminal", "show_terminal_progress")
        self._save()

    # --- images.autoResize (Pi `:966-977`) ---
    def get_image_auto_resize(self) -> bool:
        """Pi parity: ``settings-manager.ts::getImageAutoResize`` (line 966-968). Default: True."""

        i = self._settings.images
        if i is None or i.auto_resize is None:
            return True
        return i.auto_resize

    def set_image_auto_resize(self, enabled: bool) -> None:
        """Pi parity: ``settings-manager.ts::setImageAutoResize`` (line 970-977)."""

        if self._global_settings.images is None:
            self._global_settings.images = ImageSettings()
        self._global_settings.images.auto_resize = enabled
        self._mark_modified("images", "auto_resize")
        self._save()

    # --- images.blockImages (Pi `:979-990`) ---
    def get_block_images(self) -> bool:
        """Pi parity: ``settings-manager.ts::getBlockImages`` (line 979-981). Default: False."""

        i = self._settings.images
        if i is None or i.block_images is None:
            return False
        return i.block_images

    def set_block_images(self, blocked: bool) -> None:
        """Pi parity: ``settings-manager.ts::setBlockImages`` (line 983-990)."""

        if self._global_settings.images is None:
            self._global_settings.images = ImageSettings()
        self._global_settings.images.block_images = blocked
        self._mark_modified("images", "block_images")
        self._save()

    # --- enabledModels (Pi `:992-1000`) ---
    def get_enabled_models(self) -> list[str] | None:
        """Pi parity: ``settings-manager.ts::getEnabledModels`` (line 992-994)."""

        v = self._settings.enabled_models
        return list(v) if v is not None else None

    def set_enabled_models(self, patterns: list[str] | None) -> None:
        """Pi parity: ``settings-manager.ts::setEnabledModels`` (line 996-1000)."""

        self._global_settings.enabled_models = (
            list(patterns) if patterns is not None else None
        )
        self._mark_modified("enabled_models")
        self._save()

    # --- doubleEscapeAction (Pi `:1002-1010`) ---
    def get_double_escape_action(self) -> DoubleEscapeAction:
        """Pi parity: ``settings-manager.ts::getDoubleEscapeAction`` (line 1002-1004). Default: "tree"."""

        v = self._settings.double_escape_action
        return v if v is not None else "tree"

    def set_double_escape_action(self, action: DoubleEscapeAction) -> None:
        """Pi parity: ``settings-manager.ts::setDoubleEscapeAction`` (line 1006-1010)."""

        self._global_settings.double_escape_action = action
        self._mark_modified("double_escape_action")
        self._save()

    # --- treeFilterMode (Pi `:1012-1022`) ---
    def get_tree_filter_mode(self) -> TreeFilterMode:
        """Pi parity: ``settings-manager.ts::getTreeFilterMode`` (line 1012-1016).

        Default: "default". Invalid values fall back to "default" (Pi
        validates against the allowed set).
        """

        mode = self._settings.tree_filter_mode
        valid = ("default", "no-tools", "user-only", "labeled-only", "all")
        if mode in valid:
            return mode  # type: ignore[return-value]
        return "default"

    def set_tree_filter_mode(self, mode: TreeFilterMode) -> None:
        """Pi parity: ``settings-manager.ts::setTreeFilterMode`` (line 1018-1022)."""

        self._global_settings.tree_filter_mode = mode
        self._mark_modified("tree_filter_mode")
        self._save()

    # --- showHardwareCursor (Pi `:1024-1032`) ---
    def get_show_hardware_cursor(self) -> bool:
        """Pi parity: ``settings-manager.ts::getShowHardwareCursor`` (line 1024-1026).

        Settings precedence: explicit value -> ``PI_HARDWARE_CURSOR == "1"``
        env var -> ``False``. Env var preserved verbatim from Pi (Aelix-
        retained per ADR-0091 — no ``AELIX_*`` rename in 6h₇b scope).
        """

        v = self._settings.show_hardware_cursor
        if v is not None:
            return v
        return os.environ.get("PI_HARDWARE_CURSOR") == "1"

    def set_show_hardware_cursor(self, enabled: bool) -> None:
        """Pi parity: ``settings-manager.ts::setShowHardwareCursor`` (line 1028-1032)."""

        self._global_settings.show_hardware_cursor = enabled
        self._mark_modified("show_hardware_cursor")
        self._save()

    # --- editorPaddingX (Pi `:1034-1042`) ---
    def get_editor_padding_x(self) -> int:
        """Pi parity: ``settings-manager.ts::getEditorPaddingX`` (line 1034-1036). Default: 0."""

        v = self._settings.editor_padding_x
        return 0 if v is None else v

    def set_editor_padding_x(self, padding: int) -> None:
        """Pi parity: ``settings-manager.ts::setEditorPaddingX`` (line 1038-1042). Clamps to ``[0, 3]``."""

        clamped = max(0, min(3, math.floor(padding)))
        self._global_settings.editor_padding_x = clamped
        self._mark_modified("editor_padding_x")
        self._save()

    # --- autocompleteMaxVisible (Pi `:1044-1052`) ---
    def get_autocomplete_max_visible(self) -> int:
        """Pi parity: ``settings-manager.ts::getAutocompleteMaxVisible`` (line 1044-1046). Default: 5."""

        v = self._settings.autocomplete_max_visible
        return 5 if v is None else v

    def set_autocomplete_max_visible(self, max_visible: int) -> None:
        """Pi parity: ``settings-manager.ts::setAutocompleteMaxVisible`` (line 1048-1052). Clamps to ``[3, 20]``."""

        clamped = max(3, min(20, math.floor(max_visible)))
        self._global_settings.autocomplete_max_visible = clamped
        self._mark_modified("autocomplete_max_visible")
        self._save()

    # --- toolCardMaxLines (Issue #66, aelix-original) ---
    def get_tool_card_max_lines(self) -> int:
        """Cap on the NORMAL tool-card output body (Issue #66).

        Default: :data:`~aelix_ai.settings.types.DEFAULT_TOOL_CARD_MAX_LINES`
        (5 since #247), shared with the ``EventRenderer`` seed so the two ends
        of the startup handoff cannot drift apart.

        Aelix-original (no Pi analogue). Governs ONLY the normal-output card cap
        in the TUI renderer; the separate 40-line diff/error cap is unaffected.
        """

        v = self._settings.tool_card_max_lines
        if not isinstance(v, (int, float)):
            return DEFAULT_TOOL_CARD_MAX_LINES
        # Clamp on read too: a hand-edited settings.json can bypass the
        # setter's [3, 40] clamp, and the renderer field has no clamp of its own.
        return max(3, min(40, math.floor(v)))

    def set_tool_card_max_lines(self, max_lines: int) -> None:
        """Set the normal tool-card line cap (Issue #66). Clamps to ``[3, 40]``."""

        clamped = max(3, min(40, math.floor(max_lines)))
        self._global_settings.tool_card_max_lines = clamped
        self._mark_modified("tool_card_max_lines")
        self._save()

    # --- renderMaxWidth (aelix-original, issue #166) ---
    def get_render_max_width(self) -> int | None:
        """Ceiling on TUI render width, in terminal cells. ``None`` = built-in.

        Aelix-original (no Pi analogue). A CEILING, never a fixed width: the
        renderer takes ``min(terminal_columns, this)``, so lowering it narrows
        the measure on a wide terminal and it has no effect on a narrow one.

        ``None`` deliberately means "use ``tui.width``'s default" rather than
        storing a copy of that number here — the default lives in exactly one
        place, so the two cannot drift.

        Clamped on read as well as on write: a hand-edited settings.json can
        bypass the setter, and the renderer has no clamp of its own.
        """

        v = self._settings.render_max_width
        if not isinstance(v, (int, float)):
            return None
        # ``math.floor(nan)`` raises ValueError and ``math.floor(inf)`` raises
        # OverflowError, and a hand-edited settings.json can hold either
        # (``{"renderMaxWidth": 1e400}`` parses as inf). The exception would
        # escape into /settings and the startup seed, so a non-finite value is
        # treated as unset rather than as a number.
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return max(60, min(240, math.floor(v)))

    def set_render_max_width(self, max_width: int) -> None:
        """Set the render-width ceiling (issue #166). Clamps to ``[60, 240]``."""

        clamped = max(60, min(240, math.floor(max_width)))
        self._global_settings.render_max_width = clamped
        self._mark_modified("render_max_width")
        self._save()

    # --- markdown.codeBlockIndent (Pi `:1054-1056`) ---
    def get_code_block_indent(self) -> str:
        """Pi parity: ``settings-manager.ts::getCodeBlockIndent`` (line 1054-1056). Default: "  " (two spaces)."""

        m = self._settings.markdown
        if m is None or m.code_block_indent is None:
            return "  "
        return m.code_block_indent

    # --- warnings (Pi `:1058-1066`) ---
    def get_warnings(self) -> WarningSettings:
        """Pi parity: ``settings-manager.ts::getWarnings`` (line 1058-1060).

        Returns a defensive copy of the in-memory :class:`WarningSettings`
        (or an empty one when unset).
        """

        w = self._settings.warnings
        if w is None:
            return WarningSettings()
        return WarningSettings(
            anthropic_extra_usage=w.anthropic_extra_usage,
        )

    def set_warnings(self, warnings: WarningSettings) -> None:
        """Pi parity: ``settings-manager.ts::setWarnings`` (line 1062-1066)."""

        self._global_settings.warnings = WarningSettings(
            anthropic_extra_usage=warnings.anthropic_extra_usage,
        )
        self._mark_modified("warnings")
        self._save()


__all__ = [
    "SettingsManager",
    "deep_merge_settings",
]
