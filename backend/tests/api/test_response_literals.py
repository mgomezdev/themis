"""Response fields typed with a closed value set (type-safety X5).

Each field below was a bare `string` in the OpenAPI schema (so the frontend re-narrowed it with `Refine`). The set is closed because
the backend enforces it: a constant the code validates input against, a value only Themis code writes, or one derived by a fixed rule.
Two guards: the alias equals the constant it mirrors, and the published schema really carries the enum, so neither can drift."""
from typing import get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from app.api.routes.maintenance import VALID_TRIGGER_TYPES
from app.api.routes.projects import PAYMENT_STATUSES
from app.api.schemas import literals as lit
from app.api.schemas.plugins import PluginsOut
from app.main import app
from app.models import PAYMENT_METHODS, PROJECT_STAGES
from app.plugins.manifest import RENDERERS
from app.services import print_results
from app.services.abstract_printer_client import SEVERITIES
from app.services.gcode_eligibility import SOURCES
from app.services.slicer_profiles import FLOWS


def _vals(alias) -> set[str]:
    return set(get_args(alias))


def test_aliases_equal_the_constants_they_mirror():
    assert _vals(lit.ProjectStage) == set(PROJECT_STAGES)
    assert _vals(lit.PaymentStatus) == set(PAYMENT_STATUSES)
    assert _vals(lit.PaymentMethod) == set(PAYMENT_METHODS)
    assert _vals(lit.TriggerType) == set(VALID_TRIGGER_TYPES)
    assert _vals(lit.EligibilitySource) == set(SOURCES)
    assert _vals(lit.Flow) == set(FLOWS)
    assert _vals(lit.Renderer) == set(RENDERERS)
    assert _vals(lit.Severity) == set(SEVERITIES)
    assert _vals(lit.AssumedResult) == {print_results.ASSUMED_GOOD, print_results.ASSUMED_FAILED}
    assert _vals(lit.ProviderState) == _vals(lit.CapabilityState) | {"not_selected"}


def _prop(schemas: dict, model: str, field: str) -> dict:
    prop = schemas[model]["properties"][field]
    if "$ref" in prop:                                   # an enum alias referenced from components
        prop = schemas[prop["$ref"].rsplit("/", 1)[1]]
    if "items" in prop:
        prop = prop["items"]
    if "anyOf" in prop:                                  # `X | None`
        prop = next(p for p in prop["anyOf"] if p.get("type") != "null")
    return prop


CASES = [
    ("AlarmSettingsOut", "min_severity", lit.Severity), ("AlarmSettingsOut", "severities", lit.Severity),
    ("PluginUiTabOut", "renderer", lit.Renderer), ("PluginUiOut", "mode", lit.UiMode), ("PluginUiOut", "nav_placement", lit.NavPlacement),
    ("PluginInstallInfoOut", "status", lit.InstallStatus), ("PluginProvideOut", "mode", lit.Mode),
    ("PluginProvideOut", "status", lit.ProviderState), ("PluginPendingOut", "change", lit.PendingChange),
    ("InstallPreviewDetailOut", "source", lit.InstallSource), ("CapabilityOut", "mode", lit.Mode),
    ("CapabilityOut", "status", lit.CapabilityState), ("CapabilityProviderOut", "status", lit.ProviderState),
    ("CapabilityDormantDefaultOut", "reason", lit.DormantDefaultReason),
    ("PrinterModelListItem", "dormant_reason", lit.ModelDormantReason), ("SlicerMappingOut", "flow", lit.Flow),
    ("AssumedPlate", "result", lit.AssumedResult),
    ("ProjectItemOut", "kind", lit.ItemKind), ("ProjectItemOut", "pack_rule", lit.PackRule),
    ("ProjectOut", "payment_status", lit.PaymentStatus), ("ProjectOut", "stage", lit.ProjectStage),
    ("ReviewCheckOut", "level", lit.ReviewLevel), ("ReviewCheckOut", "tab", lit.ReviewTab),
    ("OrderOut", "status", lit.OrderStatus), ("OrderOut", "payment_status", lit.PaymentStatus),
    ("CustomerProjectOut", "stage", lit.ProjectStage), ("CustomerProjectOut", "status", lit.CustomerProjectStatus),
    ("CustomerProjectOut", "payment_status", lit.PaymentStatus), ("PortalProjectOut", "stage", lit.ProjectStage),
    ("PaymentOut", "method", lit.PaymentMethod),
    ("CatalogStatusOut", "status", lit.CatalogState), ("EligibleModelOut", "source", lit.EligibilitySource),
    ("LibraryFileOut", "kind", lit.LibraryFileKind), ("SlicedVersionOut", "kind", lit.SlicedFileKind),
    ("SlicedVersionOut", "stale_reasons", lit.StaleReason),
    ("PendingPrinterRemapOut", "options_kind", lit.PrinterRemapKind), ("PendingJobRemapOut", "options_kind", lit.JobRemapKind),
    ("PendingWriteOut", "source", lit.PendingWriteSource), ("PendingWriteOut", "status", lit.PendingWriteStatus),
    ("TriggerOut", "trigger_type", lit.TriggerType), ("MaintenanceItemOut", "scope", lit.MaintenanceScope),
]


@pytest.mark.parametrize(("model", "field", "alias"), CASES, ids=[f"{m}.{f}" for m, f, _ in CASES])
def test_openapi_publishes_the_closed_set(model, field, alias):
    schemas = app.openapi()["components"]["schemas"]
    assert set(_prop(schemas, model, field)["enum"]) == _vals(alias)


def test_plugin_selections_admit_a_capability_with_no_provider():
    """`plugin_host.selections()` holds `None` for a capability whose provider was cleared; the model must not reject or drop it."""
    body = {"plugins": [], "selections": {"inventory.filament": None, "slicer": "laminus"}, "pending": []}
    assert TypeAdapter(PluginsOut).validate_python(body).model_dump(mode="json")["selections"] == body["selections"]


def test_a_value_outside_the_set_is_not_served():
    """The point of the typing: an unknown value fails loudly at the response model instead of reaching the client."""
    with pytest.raises(ValidationError):
        TypeAdapter(PluginsOut).validate_python({"plugins": [{
            "id": "p", "name": "p", "version": "1", "can_test_connection": False, "description": "", "docs_url": None, "source": "upload",
            "loaded": True, "install": None, "provides": [], "requires": [], "optional": [], "defines": [], "diagnostics": [],
            "ui": {"mode": "carousel", "nav_label": "p", "nav_placement": "settings", "nav_icon": None, "tabs": []},
            "enabled": True, "active": True, "error": None}], "selections": {}, "pending": []})
