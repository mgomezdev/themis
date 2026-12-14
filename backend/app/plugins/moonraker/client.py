"""Generic Moonraker/Klipper printer client (BIZ-148): the shared transport (`plugins/_protocols/moonraker/client.py`) with the user's
declared toolhead count. Model-specific quirks belong in a model declaration or a focused subclass, never in core."""
from __future__ import annotations

from .._protocols.slot_tools import SlotTools

from dataclasses import dataclass, field
from typing import ClassVar, Any

from ...services.abstract_printer_client import ConnectionField, DiscoveredPrinter
from .._protocols.moonraker.client import MoonrakerClientBase, MoonrakerState
from .._protocols.moonraker.mmu import positions_from_mmu, trays_from_mmu
from ...services.discovery_net import Network
from collections.abc import Iterable


@dataclass
class GenericMoonrakerState(MoonrakerState):
    mmu: dict = field(default_factory=dict)       # Happy Hare `mmu` status, merged (notifications carry changed keys only)
    trays: list = field(default_factory=list)     # per-tool filament reported by the MMU (empty = none reported)


class MoonrakerClient(SlotTools, MoonrakerClientBase):
    """Without an MMU, slots are the user's declared positions. With a Happy Hare MMU (`mmu` object, BIZ-277) the printer reports
    one slot per tool, from the gate the tool maps to, and hardware wins as for the AMS and the U1."""
    printer_type: ClassVar[str] = "moonraker"
    label = "Moonraker"
    state: GenericMoonrakerState

    def _new_state(self) -> GenericMoonrakerState:
        n = len(self._extruders)
        return GenericMoonrakerState(extruder_temps=[0.0] * n, extruder_targets=[0.0] * n)

    def _extra_objects(self) -> dict:
        return {"mmu": None}          # Klipper skips an object it doesn't have, so a printer without an MMU is unaffected

    def _apply_extra(self, status: dict) -> bool:
        """Caller holds the lock. True only when the slots *as Themis reads them* change: Happy Hare flips `gate_status` 1<->2
        (available from spool / from buffer) on every toolchange and updates `action`, `filament_pos`… all print long."""
        mmu = status.get("mmu")
        if not isinstance(mmu, dict):
            return False
        self.state.mmu = {**self.state.mmu, **mmu}
        trays = trays_from_mmu(self.state.mmu)
        if trays == self.state.trays:
            return False
        self.state.trays = trays
        return True

    def _fire_trays_change(self, trays: list) -> None:
        """After the lock is released: persist the reported slots and refresh the topology, as a U1 tool-data change does."""
        super()._fire_trays_change(trays)
        self.notify_topology_changed()

    def _topology_positions(self, status: dict[str, Any], configuration: dict[str, Any], names: Iterable[str]) -> list[dict[str, Any]]:
        mmu = status.get("mmu")
        positions = positions_from_mmu(mmu) if isinstance(mmu, dict) and isinstance(mmu.get("ttg_map"), list) and mmu["ttg_map"] \
            else super()._topology_positions(status, configuration, names)
        if len(positions) > 1:
            settings = {key.casefold() for key in status['configfile']['settings']}
            if any(f'gcode_macro t{i}' not in settings for i in range(len(positions))):
                raise ValueError('Multiple filament positions require configured T0..Tn tool-selection macros')
        return positions

    @classmethod
    async def discover_host(cls, net: Network, ip: str) -> DiscoveredPrinter | None:
        return await cls._discover_moonraker(net, ip, "Moonraker / Klipper")

    @classmethod
    def connection_fields(cls) -> list[ConnectionField]:
        return cls.connection_fields_for(None)

    @classmethod
    def connection_fields_for(cls, model: str | None) -> list[ConnectionField]:
        """The form for one declared model: the Moonraker connection plus how many toolheads the machine has (a declared model
        pre-fills its own count; the custom model starts at one and the user states theirs). Stored in `connection_config`, so it is
        user-owned configuration that survives upgrades."""
        toolheads = int(getattr(model, "toolheads", 1) or 1)
        return [*cls.base_connection_fields(),
                ConnectionField(name="toolheads", label="Toolheads / extruders", field_type="number", default=toolheads, required=False, connects=False,
                                help_text="How many extruders Klipper drives (extruder, extruder1…), up to 8 before connecting. Once connected, the extruders in Klipper's config win.")]
