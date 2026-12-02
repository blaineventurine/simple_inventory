"""Location and category rename/merge/delete services end to end: services -> SQLite."""

from __future__ import annotations

from typing import Any

import pytest
import voluptuous as vol
from homeassistant.core import Event, HomeAssistant, callback

from custom_components.simple_inventory.const import (
    EVENT_ITEM_QUANTITY_CHANGED,
    EVENT_ITEM_TRANSFERRED,
    EVENT_UPDATED,
    updated_event,
)

from ..error_assertions import assert_translated_error
from ..harness import TodoStack


def _capture(hass: HomeAssistant, *event_types: str) -> list[str]:
    seen: list[str] = []

    @callback
    def _listener(event: Event) -> None:
        seen.append(str(event.event_type))

    for event_type in event_types:
        hass.bus.async_listen(event_type, _listener)
    return seen


async def _item(stack: TodoStack, name: str, inventory_id: str = "kitchen") -> dict[str, Any]:
    [item] = [
        i for i in await stack.repo.list_items_with_details(inventory_id) if i["name"] == name
    ]
    return item


async def _stock_milk(stack: TodoStack) -> None:
    """Milk: 2 in "Pnatry" (a typo), 1 in the Pantry; both without expiry or price."""
    await stack.call("add_item", inventory_id="kitchen", name="Milk", quantity=2, location="Pnatry")
    await stack.call(
        "increment_item", inventory_id="kitchen", name="Milk", amount=1, location="Pantry"
    )


async def test_rename_location_merges_and_only_signals_a_refresh(todo_stack: TodoStack) -> None:
    await _stock_milk(todo_stack)
    history_before = await todo_stack.repo.get_inventory_history("kitchen")
    seen = _capture(
        todo_stack.hass,
        updated_event("kitchen"),
        EVENT_UPDATED,
        EVENT_ITEM_QUANTITY_CHANGED,
        EVENT_ITEM_TRANSFERRED,
    )

    await todo_stack.call(
        "rename_location", inventory_name="kitchen", old_name="pnatry", name="pantry"
    )
    await todo_stack.hass.async_block_till_done()

    milk = await _item(todo_stack, "Milk")
    assert milk["locations"] == ["Pantry"]
    assert [(b["location"], b["quantity"]) for b in milk["batches"]] == [("Pantry", 3)]
    assert milk["quantity"] == 3
    assert sorted(seen) == sorted([updated_event("kitchen"), EVENT_UPDATED])
    history = await todo_stack.repo.get_inventory_history("kitchen")
    assert len(history) == len(history_before)
    assert "Pnatry" not in {e["location_to"] for e in history} | {
        e["location_from"] for e in history
    }


async def test_rename_unknown_location_names_it(todo_stack: TodoStack) -> None:
    with pytest.raises(Exception) as err:
        await todo_stack.call(
            "rename_location", inventory_id="kitchen", old_name="Cellar", name="Basement"
        )

    assert_translated_error(err.value, "location_not_found", location="Cellar", inventory="Kitchen")


@pytest.mark.parametrize("name", ["", "   ", "Fridge, Freezer"])
async def test_rename_location_rejects_blank_or_comma_names(
    todo_stack: TodoStack, name: str
) -> None:
    await _stock_milk(todo_stack)

    with pytest.raises(vol.Invalid):
        await todo_stack.call(
            "rename_location", inventory_id="kitchen", old_name="Pnatry", name=name
        )

    assert await todo_stack.repo.list_location_names("kitchen") == ["Pantry", "Pnatry"]


async def test_delete_location_keeps_the_stock_without_a_location(todo_stack: TodoStack) -> None:
    await _stock_milk(todo_stack)
    seen = _capture(todo_stack.hass, updated_event("kitchen"), EVENT_ITEM_QUANTITY_CHANGED)

    await todo_stack.call("delete_location", inventory_id="kitchen", name="PNATRY")
    await todo_stack.hass.async_block_till_done()

    milk = await _item(todo_stack, "Milk")
    assert milk["locations"] == []  # Milk only ever listed the typo
    assert sorted((b["location"], b["quantity"]) for b in milk["batches"]) == [
        ("", 2),
        ("Pantry", 1),
    ]
    assert seen == [updated_event("kitchen")]


async def test_delete_unknown_location_names_it(todo_stack: TodoStack) -> None:
    with pytest.raises(Exception) as err:
        await todo_stack.call("delete_location", inventory_id="kitchen", name="Cellar")

    assert_translated_error(err.value, "location_not_found", location="Cellar", inventory="Kitchen")


async def test_rename_category_refreshes_every_inventory_it_touched(
    todo_stack: TodoStack,
) -> None:
    await todo_stack.add_inventory("garage", "Garage")
    await todo_stack.add_inventory("attic", "Attic")
    await todo_stack.call("add_item", inventory_id="kitchen", name="Milk", category="Diary, Cold")
    await todo_stack.call("add_item", inventory_id="garage", name="Oil", category="diary")
    await todo_stack.call("add_item", inventory_id="attic", name="Box", category="Dairy")
    seen = _capture(
        todo_stack.hass,
        updated_event("kitchen"),
        updated_event("garage"),
        updated_event("attic"),
        EVENT_UPDATED,
    )

    await todo_stack.call("rename_category", old_name="Diary", name="dairy")
    await todo_stack.hass.async_block_till_done()

    assert (await _item(todo_stack, "Milk"))["categories"] == ["Dairy", "Cold"]
    assert (await _item(todo_stack, "Oil", "garage"))["categories"] == ["Dairy"]
    assert sorted(seen) == sorted(
        [updated_event("garage"), updated_event("kitchen"), EVENT_UPDATED]
    )


async def test_delete_category(todo_stack: TodoStack) -> None:
    await todo_stack.call("add_item", inventory_id="kitchen", name="Milk", category="Old, Dairy")

    await todo_stack.call("delete_category", name="old")

    assert (await _item(todo_stack, "Milk"))["categories"] == ["Dairy"]


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("rename_category", {"old_name": "Nope", "name": "Still nope"}),
        ("delete_category", {"name": "Nope"}),
    ],
)
async def test_unknown_category_names_it(
    todo_stack: TodoStack, service: str, data: dict[str, str]
) -> None:
    with pytest.raises(Exception) as err:
        await todo_stack.call(service, **data)

    assert_translated_error(err.value, "category_not_found", category="Nope")
