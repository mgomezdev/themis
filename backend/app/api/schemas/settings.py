"""Responses of `/api/v1/settings/print-conversion` (type-safety R8)."""
from __future__ import annotations

from .common import ApiModel


class ConversionProviderOut(ApiModel):
    id: str
    name: str
    inputs: list[str]
    outputs: list[str]


class ConversionRouteOut(ApiModel):
    input_kind: str
    output_kind: str
    provider_plugin_id: str | None


class ConversionBrandOut(ApiModel):
    id: str
    name: str
    provider_plugin_id: str | None


class PrintConversionOut(ApiModel):
    providers: list[ConversionProviderOut]
    routes: list[ConversionRouteOut]
    brands: list[ConversionBrandOut]


class ConversionChoiceOut(ApiModel):
    provider_plugin_id: str | None
