"""The admin / operations response models must pass through every state those routes can be in (type-safety R9): a login that is a
customer's versus the admin's, a session with no credential, a webhook destination that was never attempted, an API key that was never
used, an alarm on a deleted printer, no alarms at all.

Each model is round-tripped from the sparsest dict its route can return: a key the producer never sets must stay absent, and a key it
sets to `null` must stay `null`."""
import pytest
from pydantic import TypeAdapter, ValidationError

from app.api.schemas.admin_account import AdminAccountOut
from app.api.schemas.alarms import AcknowledgedAllOut, AlarmOut, AlarmSettingsOut, AlarmSummaryOut
from app.api.schemas.api_keys import ApiKeyCreatedOut, ApiKeyDeletedOut, ApiKeyOut
from app.api.schemas.auth import DetailOut, LoginOut, SessionOut
from app.api.schemas.health import HealthOut
from app.api.schemas.maintenance import (
    DueStatusOut, MaintenanceDoneOut, MaintenanceItemOut, MaintenanceTemplateOut,
)
from app.api.schemas.webhooks import WebhookDestinationOut, WebhookTestOut
from app.services.maintenance_service import COMMON_MAINTENANCE_TEMPLATES


def _round_trip(model, data):
    return TypeAdapter(model).validate_python(data).model_dump(mode="json", exclude_unset=True)


# ---- session -----------------------------------------------------------------------------------------------------------------------

def test_a_customer_login_has_no_admin_key():
    body = {"key": "k", "customer": {"id": 1, "name": "A", "email": "a@example.com"}}
    assert _round_trip(LoginOut, body) == body


def test_an_admin_login_keeps_admin_true_and_a_null_customer():
    body = {"key": "k", "customer": None, "admin": True}
    assert _round_trip(LoginOut, body) == body


def test_a_request_without_a_credential_has_no_role_and_no_customer():
    body = {"local": False, "role": None, "customer": None, "scopes": []}
    assert _round_trip(SessionOut, body) == body


def test_key_name_appears_only_when_identity_was_asked_for():
    plain = {"local": False, "role": "staff", "customer": None, "scopes": ["a"]}
    assert "key_name" not in _round_trip(SessionOut, plain)
    named = {**plain, "key_name": None}
    assert _round_trip(SessionOut, named) == named


def test_recovery_answers_a_detail_message():
    assert _round_trip(DetailOut, {"detail": "x"}) == {"detail": "x"}


def test_health():
    body = {"status": "ok", "version": "unknown", "git_sha": "unknown"}
    assert _round_trip(HealthOut, body) == body


# ---- api keys / admin account ------------------------------------------------------------------------------------------------------

_KEY = {"id": 1, "name": "n", "key_prefix": "abc", "scopes": [], "enabled": True, "created_at": "2026-01-01T00:00:00",
        "last_used_at": None, "revoked_at": None, "expires_at": None}


def test_a_never_used_key_keeps_its_null_timestamps_and_never_exposes_a_hash():
    assert _round_trip(ApiKeyOut, _KEY) == _KEY
    # A model is a whitelist: a hash that leaked into the dict would be dropped, not served.
    assert "key_hash" not in _round_trip(ApiKeyOut, {**_KEY, "key_hash": "deadbeef"})
    assert "key" not in _round_trip(ApiKeyOut, {**_KEY, "key": "raw"})


def test_only_the_create_response_carries_the_plaintext_key():
    assert _round_trip(ApiKeyCreatedOut, {**_KEY, "key": "raw"}) == {**_KEY, "key": "raw"}
    with pytest.raises(ValidationError):
        ApiKeyCreatedOut.model_validate(_KEY)


def test_api_key_deleted_and_scopes_list():
    assert _round_trip(ApiKeyDeletedOut, {"ok": True}) == {"ok": True}
    assert TypeAdapter(list[str]).validate_python(["a:read"]) == ["a:read"]


def test_admin_account_exposes_whether_a_password_is_set_not_the_hash():
    body = {"username": "admin", "password_set": False, "allow_local_login": True, "full_access_keys": 0}
    assert _round_trip(AdminAccountOut, body) == body
    assert "password_hash" not in _round_trip(AdminAccountOut, {**body, "password_hash": "x"})


# ---- webhooks ----------------------------------------------------------------------------------------------------------------------

def test_a_destination_that_was_never_attempted_keeps_its_nulls():
    body = {"id": 1, "name": "n", "url": None, "has_secret": False, "events": [], "enabled": True, "created_at": "t", "updated_at": "t",
            "last_attempt_at": None, "last_success_at": None, "last_status": None, "last_error": None}
    assert _round_trip(WebhookDestinationOut, body) == body
    assert "secret" not in _round_trip(WebhookDestinationOut, {**body, "secret": "s"})


def test_a_webhook_test_that_never_reached_the_receiver_has_no_status():
    body = {"ok": False, "status": None, "error": "boom"}
    assert _round_trip(WebhookTestOut, body) == body


# ---- alarms ------------------------------------------------------------------------------------------------------------------------

def test_an_alarm_on_a_removed_printer_keeps_its_null_name_and_nulls():
    body = {"id": 1, "printer_id": 2, "printer_name": None, "code": "c", "severity": "info", "message": "m", "source": None,
            "help_url": None, "first_seen": "t", "last_seen": "t", "resolved_at": None, "acknowledged_at": None, "active": True}
    assert _round_trip(AlarmOut, body) == body


def test_no_alarms_summarises_to_a_null_worst():
    body = {"count": 0, "worst": None, "printers": []}
    assert _round_trip(AlarmSummaryOut, body) == body


def test_alarm_settings_and_acknowledge_all():
    body = {"min_severity": "error", "severities": ["info", "warning", "error", "fatal"]}
    assert _round_trip(AlarmSettingsOut, body) == body
    assert _round_trip(AcknowledgedAllOut, {"acknowledged": 0}) == {"acknowledged": 0}


# ---- maintenance -------------------------------------------------------------------------------------------------------------------

def test_a_general_item_without_triggers_keeps_null_vendor_model_and_notes():
    body = {"id": 1, "name": "n", "scope": "general", "machine_vendor": None, "machine_model": None, "enabled": True, "notes": None,
            "can_hold": False, "triggers": []}
    assert _round_trip(MaintenanceItemOut, body) == body


def test_trigger_amount_keeps_int_versus_float():
    item = {"id": 1, "name": "n", "scope": "general", "machine_vendor": None, "machine_model": None, "enabled": True, "notes": None,
            "can_hold": True, "triggers": [{"id": 1, "trigger_type": "calendar", "amount": 2, "unit": "months", "hold_after": None},
                                           {"id": 2, "trigger_type": "job_count", "amount": 2.5, "unit": None, "hold_after": 1}]}
    out = _round_trip(MaintenanceItemOut, item)
    assert out == item
    assert type(out["triggers"][0]["amount"]) is int and type(out["triggers"][1]["amount"]) is float


def test_every_shipped_template_fits_the_model():
    for template in COMMON_MAINTENANCE_TEMPLATES:
        assert _round_trip(MaintenanceTemplateOut, template) == template


def test_due_status_and_done_rows():
    row = {"printer_id": 1, "printer_name": "p", "item_id": 2, "item_name": "i", "due": False, "last_done_at": "t",
           "can_hold": True, "overdue": None, "held": False, "hold_reason": None, "snoozed_until": None}
    assert _round_trip(DueStatusOut, row) == row
    done = {"printer_id": 1, "item_id": 2, "last_done_at": "t"}
    assert _round_trip(MaintenanceDoneOut, done) == done
