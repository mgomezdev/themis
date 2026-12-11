from pydantic import BaseModel


class ProviderVersionsOut(BaseModel):
    provider_id: str
    supported: bool
    default: str | None
    versions: list[str]
    error: str | None


class PinnedPrinterOut(BaseModel):
    printer_id: int
    printer_name: str
    provider_id: str | None
    pinned_version: str
    default_version: str | None
    behind: bool
    installed: bool | None


class SlicerVersionsOut(BaseModel):
    providers: list[ProviderVersionsOut]
    pinned: list[PinnedPrinterOut]
