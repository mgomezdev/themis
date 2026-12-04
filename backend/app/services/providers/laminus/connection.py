"""Laminus connection config (BIZ-260): the plugin-owned settings (service URL) and the connection test with distinct
unconfigured / unavailable / healthy states. The plugin package `app/plugins/laminus` exposes these through the plugin host;
core reads the URL via `slicing.configured_server_url()` and gets the adapter from `LaminusConnection.slicing_provider()`
(the plugin instance owns the connection-level options below; slicing settings stay Themis-owned).

The URL arrives already resolved by the host (BIZ-289): saved setting > deprecated `LAMINUS_SIDECAR_URL` (read by core) >
`app/plugins/laminus/defaults.toml`. This module never reads the environment."""
from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field, field_validator

from ..slicing import SlicingProviderError
from .sidecar_client import DEFAULT_POLL_TIMEOUT_S, DEFAULT_REQUEST_TIMEOUT_S
from .adapter import LaminusSlicingProvider
from .constructor import LaminusProjectConstructor
from .producer import LaminusGcodeProducer
from .translation import TranslationRule, parse_rules  # noqa: F401  (parse_rules: re-exported for the plugin's route)

DEFAULT_HEALTH_TIMEOUT_S = 5.0
PLUGIN_VERSION = "1.0.0"      # keep equal to the manifest version (tests pin it)

UNCONFIGURED, UNAVAILABLE, HEALTHY = "unconfigured", "unavailable", "healthy"


class LaminusSettings(BaseModel):
    url: str | None = Field(
        default=None, title="Service URL",
        description="Base URL of the Laminus service, e.g. http://orca:5000. Blank uses the shipped default.")

    # Connection-level tuning (BIZ-288). Shipped values live in the plugin's defaults.toml; blank/null = use them (the model
    # default is the same number, so a bare model behaves identically).
    health_timeout_s: float | None = Field(
        default=DEFAULT_HEALTH_TIMEOUT_S, gt=0, le=600, title="Health check timeout (s)",
        description="How long the connection test waits for the service to answer.")
    request_timeout_s: float | None = Field(
        default=DEFAULT_REQUEST_TIMEOUT_S, gt=0, le=7200, title="Request timeout (s)",
        description="Per-request client timeout for slice, arrange and pack calls. Keep it above the service's own slice timeout (600 s).")
    poll_timeout_s: float | None = Field(
        default=DEFAULT_POLL_TIMEOUT_S, gt=0, le=7200, title="Slice wait ceiling (s)",
        description="How long Themis waits for a slice job to finish before giving up on it.")

    # BIZ-385: rewrites of the settings carried from an uploaded 3MF (rename / map / clamp / drop). None = the shipped list in
    # the plugin's defaults.toml; a saved list replaces it whole. Edited on the "Setting translations" tab.
    translation_rules: list[TranslationRule] | None = Field(
        default=None, title="Setting translations",
        description="Edited on the Setting translations tab.", json_schema_extra={"x-themis-tab": "translations"})

    @field_validator("url")
    @classmethod
    def _clean(cls, v: str | None) -> str | None:
        v = (v or "").strip().rstrip("/")
        if not v:
            return None
        if not v.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return v


class ConnectionStateError(Exception):
    state = UNAVAILABLE


class NotConfigured(ConnectionStateError):
    state = UNCONFIGURED


class Unavailable(ConnectionStateError):
    state = UNAVAILABLE


def clean_url(value: str | None) -> str | None:
    """Normalise a resolved URL (strip, no trailing slash). None = unconfigured."""
    return (value or "").strip().rstrip("/") or None


def rules_digest(rules: tuple[TranslationRule, ...]) -> str:
    """sha256 of the rules as slicing sees them (notes left out)."""
    import hashlib
    import json
    return hashlib.sha256(json.dumps([r.model_dump(exclude={"note"}) for r in rules], sort_keys=True).encode()).hexdigest()


# `rules_digest` of the shipped defaults as of BIZ-385 (tests/services/test_laminus_translation.py pins defaults.toml to it).
BASELINE_RULES_DIGEST = "4b7d90ecd5ccdeb746dc66edc2d43f70f9ed24fcecb43625755edbdbb271403b"


class LaminusConnection:
    """The plugin instance: holds validated settings and answers `test_connection` (also used for unsaved drafts)."""

    def __init__(self, settings: LaminusSettings) -> None:
        self.url = clean_url(settings.url)
        self.health_timeout_s = settings.health_timeout_s or DEFAULT_HEALTH_TIMEOUT_S
        self.request_timeout_s = settings.request_timeout_s or DEFAULT_REQUEST_TIMEOUT_S
        self.poll_timeout_s = settings.poll_timeout_s or DEFAULT_POLL_TIMEOUT_S
        self.translation_rules: tuple[TranslationRule, ...] = tuple(settings.translation_rules or ())

    def cache_salt(self) -> str:
        """What of this plugin's settings changes slice output beyond the request: the translation rules (BIZ-385). Empty only
        while they are exactly the BIZ-385 baseline (which mirrors the service's own -1 clamp), so cache keys made before the
        rules existed stay valid. Anything else — customized rules, or a later release changing the shipped defaults — salts
        the key, so no slice cached under other rules is reused. Notes never change output, so they are left out."""
        digest = rules_digest(self.translation_rules)
        return "" if digest == BASELINE_RULES_DIGEST else "rules:" + digest[:16]

    def slicing_provider(self, url: str | None = None) -> LaminusSlicingProvider | None:
        """The adapter for `url` (default: the configured one) carrying this plugin's options; None while unconfigured."""
        url = url or self.url
        if not url:
            return None
        from .adapter import LaminusSlicingProvider
        return LaminusSlicingProvider(url, request_timeout_s=self.request_timeout_s, poll_timeout_s=self.poll_timeout_s)

    def gcode_producer(self, url: str | None = None) -> LaminusGcodeProducer | None:
        """The neutral `GcodeProducer` (BIZ-291) over this plugin's adapter; None while unconfigured."""
        slicing = self.slicing_provider(url)
        if slicing is None:
            return None
        from .producer import LaminusGcodeProducer
        return LaminusGcodeProducer(slicing, version=PLUGIN_VERSION, translation_rules=self.translation_rules)

    def project_constructor(self, url: str | None = None) -> LaminusProjectConstructor | None:
        """The neutral `ProjectConstructor` (`3mf.construct`, BIZ-296) for `url` (default: the configured one); None while unconfigured."""
        url = url or self.url
        if not url:
            return None
        from .constructor import LaminusProjectConstructor
        return LaminusProjectConstructor(url, version=PLUGIN_VERSION, request_timeout_s=self.request_timeout_s)

    async def test_connection(self) -> dict:
        slicing = self.slicing_provider()
        if slicing is None:
            raise NotConfigured("Not configured: set the Laminus service URL.")
        try:
            info = await asyncio.to_thread(slicing.health, self.health_timeout_s)
        except SlicingProviderError as e:                  # includes "not ready" (still starting / building its catalog)
            raise Unavailable(f"Unavailable: {e}") from e
        return {"state": HEALTHY, "version": info.get("version") if isinstance(info, dict) else None}
