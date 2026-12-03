"""Domain-wide category services.

Categories are shared by every inventory, so, like backup/restore, these act on the shared
repository rather than one inventory's coordinator, then signal every inventory they touched.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError

from ..const import DOMAIN, EVENT_UPDATED, FIELD_NAME, updated_event
from ..data import get_hub, get_repository
from ..storage.repository import InventoryRepository


class CategoryService:
    """Handlers for rename_category and delete_category."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def async_rename_category(self, call: ServiceCall) -> None:
        """Rename a category, merging into an existing one of the new name."""
        old_name: str = call.data["old_name"]
        touched = await self._repository().rename_category(old_name, call.data[FIELD_NAME])
        self._after_change(old_name, touched)

    async def async_delete_category(self, call: ServiceCall) -> None:
        """Delete a category from every item of every inventory."""
        name: str = call.data[FIELD_NAME]
        self._after_change(name, await self._repository().delete_category(name))

    def _repository(self) -> InventoryRepository:
        repository = get_repository(self.hass)
        if repository is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_inventories_configured"
            )
        return repository

    def _after_change(self, name: str, inventory_ids: tuple[str, ...] | None) -> None:
        """Signal the inventories whose items changed; None means no such category."""
        if inventory_ids is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="category_not_found",
                translation_placeholders={"category": name},
            )
        hub = get_hub(self.hass)
        if hub is not None:
            hub.invalidate(None)
        for inventory_id in inventory_ids:
            if hub is not None:
                hub.invalidate(inventory_id)
            self.hass.bus.async_fire(updated_event(inventory_id))
        self.hass.bus.async_fire(EVENT_UPDATED)
