"""Print artifact requirements and format classification shared by jobs and settings."""
from ..closed_values import coerce_closed
from .providers.contract import ArtifactKind, InputKind

MODEL_INPUTS = (InputKind.MODEL_3MF, InputKind.STL)
PRINT_OUTPUTS = (ArtifactKind.GCODE, ArtifactKind.GCODE_3MF)
SUFFIXES = {ArtifactKind.GCODE: ".gcode", ArtifactKind.GCODE_3MF: ".gcode.3mf"}


def model_input(filename: str | None) -> InputKind:
    return InputKind.STL if (filename or "").lower().endswith(".stl") else InputKind.MODEL_3MF


def required_output(printer_type: str | None) -> ArtifactKind:
    from .printer_client_factory import client_class

    driver = client_class(printer_type) if printer_type else None
    declared = getattr(driver, "print_artifact_kind", None)
    # Legacy archive-only drivers used the two acceptance flags.
    if declared != ArtifactKind.GCODE_3MF and getattr(driver, "raw_gcode_supported", None) is False \
            and getattr(driver, "sliced_archive_supported", None) is True:
        return ArtifactKind.GCODE_3MF
    if declared is None:
        return ArtifactKind.GCODE
    # A printer plugin declares its output; a value that is not a printable artifact falls back to plain G-code, with a warning.
    return ArtifactKind(coerce_closed(declared, [k.value for k in PRINT_OUTPUTS], ArtifactKind.GCODE.value,
                                      what="printer plugin print_artifact_kind"))


def accepts_output(printer_type: str, kind: str) -> bool:
    from .printer_client_factory import client_class

    if kind == required_output(printer_type):
        return True
    driver = client_class(printer_type)
    flag = "raw_gcode_supported" if kind == ArtifactKind.GCODE else "sliced_archive_supported"
    # A driver can opt into a second format. Ignore inherited defaults below its declaration.
    for base in driver.__mro__ if driver is not None else ():
        if flag in base.__dict__:
            return bool(base.__dict__[flag])
        if "print_artifact_kind" in base.__dict__:
            break
    return False


def sliced_kind(artifact_kind: str | None) -> str:
    """The `kind` a sliced version reports: its stored `artifact_kind` (`gcode` | `gcode_3mf`, written from the slice request's
    output kind), not the library file's current name, which the user can rename to any extension."""
    return coerce_closed(artifact_kind, [k.value for k in PRINT_OUTPUTS], ArtifactKind.GCODE.value, what="sliced version artifact_kind")
