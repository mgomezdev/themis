"""Responses of `/api/v1/plugins`, `/api/v1/capabilities` and `/api/v1/system/restart` (type-safety R8).

The envelope is Themis's; a plugin's own parts (its settings values, the JSON schema of its settings form, its stored state, a schema
tab's document, a connection-test `state`/`version`) are plugin-defined and stay `JsonObject` / `JsonValue`. Secret settings never appear:
`PluginDetailOut.secrets` is `{field: is_set}` only, and `settings` omits every secret field.

States the suite does not reach: an installed plugin that is not loaded (staged for restart, or failed to import) is listed with a
stripped-down `ui` (no `redirects` / `connection_status`) and empty capability lists, so those two keys are optional and the routes serve
`PluginSummaryOut` with `response_model_exclude_unset=True`."""
from __future__ import annotations

from pydantic import JsonValue

from .common import ApiModel, JsonObject, OpenModel
from .literals import CapabilityState, DormantDefaultReason, InstallSource, InstallStatus, PendingChange, ProviderState, Renderer


class PluginUiTabOut(ApiModel):
    id: str
    label: str
    renderer: Renderer
    component: str | None
    requires: str | None


class PluginUiOut(ApiModel):
    mode: str                           # a plugin declares it; the manifest does not validate it at runtime, so it stays a string
    nav_label: str
    nav_placement: str                  # idem
    nav_icon: str | None
    tabs: list[PluginUiTabOut]
    redirects: list[dict[str, str]] | None = None          # `{from, tab}` (`from` is a Python keyword); absent for a plugin that is installed but not loaded
    connection_status: bool | None = None                  # idem


class PluginInstallInfoOut(ApiModel):
    """What the installer knows about a non-bundled plugin."""
    status: InstallStatus
    version: str
    previous_version: str | None
    publisher: str | None
    source_url: str | None
    ref: str | None
    commit_sha: str | None
    archive_sha256: str
    installed_at: str
    error: str | None
    can_rollback: bool
    can_check_updates: bool


class PluginProvideOut(ApiModel):
    capability: str
    version: int
    features: list[str]
    selected: bool
    mode: str                           # a plugin-defined capability declares it unvalidated
    status: ProviderState
    waiting_on: list[str]


class PluginRefOut(ApiModel):
    capability: str
    min_version: int


class PluginDiagnosticOut(ApiModel):
    scope: str
    message: str


class PluginSummaryOut(ApiModel):
    id: str
    name: str
    version: str
    description: str
    can_test_connection: bool
    docs_url: str | None
    source: str
    loaded: bool
    install: PluginInstallInfoOut | None
    provides: list[PluginProvideOut]
    requires: list[PluginRefOut]
    optional: list[PluginRefOut]
    defines: list[str]
    ui: PluginUiOut
    diagnostics: list[PluginDiagnosticOut]
    enabled: bool
    active: bool
    error: str | None


class PluginPendingOut(ApiModel):
    plugin_id: str
    name: str
    version: str
    change: PendingChange


class PluginsOut(ApiModel):
    plugins: list[PluginSummaryOut]
    selections: dict[str, str | None]
    pending: list[PluginPendingOut]


class PluginMigrationsOut(ApiModel):
    shipped: list[int]
    applied: list[int]


class PluginDataOut(ApiModel):
    host_api: int
    supported_host_api: list[int]
    table_prefix: str
    tables: list[str]
    migrations: PluginMigrationsOut


class PluginDetailOut(PluginSummaryOut):
    printer_discovery: bool
    settings: JsonObject                 # the plugin's own non-secret settings (stored values over model defaults)
    secrets: dict[str, bool]             # secret field -> is set; never the value
    settings_schema: JsonObject          # the plugin's settings model as JSON schema
    settings_schema_version: int
    secret_fields: list[str]
    state: JsonObject
    data: PluginDataOut


class PluginTabSchemaOut(OpenModel):
    """A `schema` tab's document (docs/plugins.md "Declarative UI"): the plugin owns it, and it was validated when the plugin registered.
    `schema_version` is optional in the document (defaults to 1), so it stays absent when the plugin left it out."""
    schema_version: int | None = None
    title: str | None = None
    blocks: list[JsonObject] | None = None


class PluginTestOut(ApiModel):
    """`message` only on a failure; `version` only on success; `state` when the plugin names one. A plugin owns `version` and `state`."""
    ok: bool
    message: str | None = None
    version: JsonValue = None
    state: JsonValue = None


# --- install / upgrade / rollback / uninstall / restart ---------------------------------------------------------------------------

class InstallPreviewCapOut(ApiModel):
    capability: str
    version: int


class InstallPreviewRefOut(ApiModel):
    capability: str
    min_version: int


class InstallPreviewDetailOut(ApiModel):
    """A staged (validated) package, before anything is installed. `token` commits it."""
    token: str
    id: str
    name: str
    version: str
    provides: list[InstallPreviewCapOut]
    requires: list[InstallPreviewRefOut]
    optional: list[InstallPreviewRefOut]
    defines: list[str]
    publisher: str | None
    description: str
    source: InstallSource
    source_url: str | None
    ref: str | None
    commit_sha: str | None
    archive_sha256: str
    min_themis: str | None


class InstallPreviewOut(ApiModel):
    preview: InstallPreviewDetailOut


class InstallResultOut(ApiModel):
    """A committed install / upgrade / rollback / uninstall: it only takes effect at the next restart."""
    id: str
    name: str
    version: str
    status: str
    install: PluginInstallInfoOut | None
    restart_required: bool


class UpdateCheckOut(ApiModel):
    update_available: bool
    ref: str
    current_commit: str | None
    latest_commit: str


class RestartPendingOut(ApiModel):
    plugin_id: str
    version: str
    status: str


class RestartStatusOut(ApiModel):
    pending: list[RestartPendingOut]
    printing: list[str]


class RestartingOut(ApiModel):
    restarting: bool


# --- capabilities -----------------------------------------------------------------------------------------------------------------

class CapabilityProviderOut(ApiModel):
    plugin_id: str
    name: str
    version: int
    enabled: bool
    status: ProviderState
    waiting_on: list[str]


class CapabilityDormantDefaultOut(ApiModel):
    plugin_id: str
    reason: DormantDefaultReason


class CapabilityRequiredByOut(ApiModel):
    plugin_id: str
    min_version: int


class CapabilityOut(ApiModel):
    id: str
    version: int
    label: str
    description: str
    definer: str | None
    mode: str                           # idem
    dormant_default: CapabilityDormantDefaultOut | None
    features: list[str]
    required_methods: list[str]
    selected: str | None
    explicit: bool
    status: CapabilityState
    waiting_on: list[str]
    error: str | None
    providers: list[CapabilityProviderOut]
    requires_by: list[CapabilityRequiredByOut]


class CapabilitiesOut(ApiModel):
    capabilities: list[CapabilityOut]


class ProviderChoiceOut(ApiModel):
    capability: str
    plugin_id: str | None
    explicit: bool
