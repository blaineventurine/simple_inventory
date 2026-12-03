"""Renaming, merging and deleting locations and categories (real SQLite)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.simple_inventory.const import FIELD_NAME
from custom_components.simple_inventory.storage.repository import InventoryRepository


@pytest.fixture
async def repo(hass_with_tmp_config: HomeAssistant) -> AsyncGenerator[InventoryRepository, None]:
    repository = InventoryRepository(hass_with_tmp_config, db_filename="names.db")
    await repository.async_initialize()
    await repository.upsert_inventory("inv", "Kitchen")
    await repository.upsert_inventory("garage", "Garage")
    try:
        yield repository
    finally:
        await repository.async_close()


async def _item(
    repo: InventoryRepository,
    name: str,
    *,
    inventory_id: str = "inv",
    locations: tuple[str, ...] = (),
    categories: tuple[str, ...] = (),
) -> str:
    item_id = await repo.create_item(inventory_id, {FIELD_NAME: name})
    await repo.set_item_locations(
        item_id, [await repo.ensure_location(inventory_id, loc) for loc in locations]
    )
    await repo.set_item_categories(item_id, [await repo.ensure_category(c) for c in categories])
    return item_id


async def _details(repo: InventoryRepository, name: str, inventory_id: str = "inv") -> Any:
    [item] = [i for i in await repo.list_items_with_details(inventory_id) if i[FIELD_NAME] == name]
    return item


def _batches(item: dict[str, Any]) -> list[tuple[Any, ...]]:
    return sorted(
        (b["location"], b["expiry_date"], b["unit_price"], b["quantity"], b["purchased_at"])
        for b in item["batches"]
    )


# --- locations ---------------------------------------------------------------------------


async def test_rename_location_in_place_keeps_links_and_stock(repo: InventoryRepository) -> None:
    milk = await _item(repo, "Milk", locations=("Pnatry", "Fridge"))
    pantry = await repo.ensure_location("inv", "Pnatry")
    await repo.add_stock(milk, "inv", 2, location_id=pantry, purchased_at="2026-10-01")

    assert await repo.rename_location("inv", "pnatry", "Pantry") is True

    item = await _details(repo, "Milk")
    assert item["locations"] == ["Pantry", "Fridge"]
    assert _batches(item) == [("Pantry", "", 0, 2, "2026-10-01")]
    assert await repo.list_location_names("inv") == ["Fridge", "Pantry"]


async def test_rename_location_changes_only_the_casing(repo: InventoryRepository) -> None:
    await _item(repo, "Milk", locations=("pantry",))

    assert await repo.rename_location("inv", "PANTRY", "Pantry") is True

    assert await repo.list_location_names("inv") == ["Pantry"]
    assert (await _details(repo, "Milk"))["locations"] == ["Pantry"]


async def test_rename_location_onto_an_existing_one_merges(repo: InventoryRepository) -> None:
    # Milk lists both (typo first), Eggs only the typo, Jam only the target.
    milk = await _item(repo, "Milk", locations=("Pnatry", "Fridge", "Pantry"))
    eggs = await _item(repo, "Eggs", locations=("Fridge", "Pnatry"))
    await _item(repo, "Jam", locations=("Pantry",))
    typo = await repo.ensure_location("inv", "Pnatry")
    pantry = await repo.ensure_location("inv", "Pantry")
    # Same expiry and price on both sides: combined, earliest purchase kept.
    await repo.add_stock(
        milk, "inv", 2, location_id=typo, expiry_date="2026-12-01", purchased_at="2026-10-05"
    )
    await repo.add_stock(
        milk, "inv", 1, location_id=pantry, expiry_date="2026-12-01", purchased_at="2026-10-09"
    )
    # Different price: moved, not combined.
    await repo.add_stock(milk, "inv", 4, location_id=typo, unit_price=2, purchased_at="2026-10-01")
    await repo.add_stock(eggs, "inv", 6, location_id=typo, purchased_at="2026-10-02")

    assert await repo.rename_location("inv", "Pnatry", "pantry") is True

    assert await repo.list_location_names("inv") == ["Fridge", "Pantry"]  # target casing kept
    milk_item = await _details(repo, "Milk")
    assert milk_item["locations"] == ["Pantry", "Fridge"]  # first location stays first
    assert milk_item["quantity"] == 7
    assert _batches(milk_item) == [
        ("Pantry", "", 2, 4, "2026-10-01"),
        ("Pantry", "2026-12-01", 0, 3, "2026-10-05"),
    ]
    eggs_item = await _details(repo, "Eggs")
    assert eggs_item["locations"] == ["Fridge", "Pantry"]
    assert _batches(eggs_item) == [("Pantry", "", 0, 6, "2026-10-02")]
    assert (await _details(repo, "Jam"))["locations"] == ["Pantry"]


async def test_rename_location_rewrites_history_of_its_inventory_only(
    repo: InventoryRepository,
) -> None:
    milk = await _item(repo, "Milk", locations=("Pnatry",))
    oil = await _item(repo, "Oil", inventory_id="garage", locations=("Pnatry",))
    await repo.record_history_event(
        milk, "inv", "transfer", 1, 1, 1, location_from="Pnatry", location_to="Fridge"
    )
    await repo.record_history_event(milk, "inv", "increment", 1, 0, 1, location_to="Pnatry")
    await repo.record_history_event(oil, "garage", "increment", 1, 0, 1, location_to="Pnatry")

    await repo.rename_location("inv", "Pnatry", "Pantry")

    kitchen = await repo.get_inventory_history("inv")
    assert sorted((e["location_from"], e["location_to"]) for e in kitchen) == [
        ("", "Pantry"),
        ("Pantry", "Fridge"),
    ]
    [garage] = await repo.get_inventory_history("garage")
    assert garage["location_to"] == "Pnatry"
    assert await repo.list_location_names("garage") == ["Pnatry"]


async def test_rename_unknown_location_changes_nothing(repo: InventoryRepository) -> None:
    await _item(repo, "Milk", locations=("Fridge",))

    assert await repo.rename_location("inv", "Cellar", "Basement") is False
    assert await repo.rename_location("garage", "Fridge", "Cooler") is False

    assert await repo.list_location_names("inv") == ["Fridge"]
    assert await repo.list_location_names("garage") == []


async def test_delete_location_unassigns_items_and_unlocates_stock(
    repo: InventoryRepository,
) -> None:
    milk = await _item(repo, "Milk", locations=("Pnatry", "Fridge"))
    typo = await repo.ensure_location("inv", "Pnatry")
    fridge = await repo.ensure_location("inv", "Fridge")
    await repo.add_stock(milk, "inv", 2, location_id=typo, purchased_at="2026-10-05")
    await repo.add_stock(milk, "inv", 1, location_id=None, purchased_at="2026-10-01")
    await repo.add_stock(milk, "inv", 3, location_id=fridge, purchased_at="2026-10-02")
    await repo.record_history_event(milk, "inv", "increment", 2, 0, 2, location_to="Pnatry")

    assert await repo.delete_location("inv", "pnatry") is True

    assert await repo.list_location_names("inv") == ["Fridge"]
    item = await _details(repo, "Milk")
    assert item["locations"] == ["Fridge"]
    assert item["quantity"] == 6
    assert _batches(item) == [("", "", 0, 3, "2026-10-01"), ("Fridge", "", 0, 3, "2026-10-02")]
    [event] = await repo.get_inventory_history("inv")
    assert event["location_to"] == "Pnatry"  # history is left as recorded


async def test_delete_unknown_location_is_false(repo: InventoryRepository) -> None:
    assert await repo.delete_location("inv", "Nowhere") is False


async def test_list_locations_counts_items_linked_or_stocked(repo: InventoryRepository) -> None:
    milk = await _item(repo, "Milk", locations=("Fridge",))
    await _item(repo, "Eggs", locations=("Fridge", "Pantry"))
    await repo.ensure_location("inv", "Cellar")
    pantry = await repo.ensure_location("inv", "Pantry")
    await repo.add_stock(milk, "inv", 1, location_id=pantry, purchased_at="2026-10-01")
    await _item(repo, "Oil", inventory_id="garage", locations=("Fridge",))

    assert await repo.list_locations("inv") == [
        {"name": "Cellar", "item_count": 0},
        {"name": "Fridge", "item_count": 2},
        {"name": "Pantry", "item_count": 2},
    ]


# --- categories --------------------------------------------------------------------------


async def test_rename_category_in_place(repo: InventoryRepository) -> None:
    await _item(repo, "Milk", categories=("Diary", "Cold"))
    await _item(repo, "Oil", inventory_id="garage", categories=("Diary",))

    assert await repo.rename_category("diary", "Dairy") == ("garage", "inv")

    assert (await _details(repo, "Milk"))["categories"] == ["Dairy", "Cold"]
    assert (await _details(repo, "Oil", "garage"))["categories"] == ["Dairy"]


async def test_rename_category_onto_an_existing_one_merges(repo: InventoryRepository) -> None:
    await _item(repo, "Milk", categories=("Diary", "Cold", "Dairy"))
    await _item(repo, "Cheese", categories=("Diary",))
    await _item(repo, "Oil", inventory_id="garage", categories=("Dairy",))

    # Only items that listed the renamed category change.
    assert await repo.rename_category("Diary", "DAIRY") == ("inv",)

    assert (await _details(repo, "Milk"))["categories"] == ["Dairy", "Cold"]
    assert (await _details(repo, "Cheese"))["categories"] == ["Dairy"]
    assert (await _details(repo, "Oil", "garage"))["categories"] == ["Dairy"]
    assert [c["name"] for c in await repo.list_categories()] == [
        "Cold",
        "Dairy",
    ]


async def test_rename_unknown_category_is_none(repo: InventoryRepository) -> None:
    assert await repo.rename_category("Nope", "Still nope") is None


async def test_delete_category_unlinks_every_inventory(repo: InventoryRepository) -> None:
    await _item(repo, "Milk", categories=("Old", "Dairy"))
    await _item(repo, "Oil", inventory_id="garage", categories=("old",))
    await repo.ensure_category("Unused")

    assert await repo.delete_category("OLD") == ("garage", "inv")
    assert await repo.delete_category("Unused") == ()
    assert await repo.delete_category("Old") is None

    assert (await _details(repo, "Milk"))["categories"] == ["Dairy"]
    assert (await _details(repo, "Oil", "garage"))["categories"] == []


async def test_list_categories_counts_items_of_every_inventory(
    repo: InventoryRepository,
) -> None:
    await _item(repo, "Milk", categories=("Dairy",))
    await _item(repo, "Oil", inventory_id="garage", categories=("Dairy", "Car"))
    await repo.ensure_category("Unused")

    assert await repo.list_categories() == [
        {"name": "Car", "item_count": 1},
        {"name": "Dairy", "item_count": 2},
        {"name": "Unused", "item_count": 0},
    ]


async def test_names_with_stray_whitespace_match_trimmed_and_caseless(
    repo: InventoryRepository,
) -> None:
    # The legacy JSON migration stored names unstripped; the service schema strips.
    conn = repo._connection()
    await conn.execute("INSERT INTO locations (inventory_id, name) VALUES ('inv', ' Pantry ')")
    await conn.execute("INSERT INTO categories (name) VALUES (' Dairy ')")
    await conn.commit()

    assert await repo.rename_location("inv", "pantry", "Larder") is not None
    assert await repo.list_location_names("inv") == ["Larder"]
    assert await repo.delete_category("dairy") == ()
    assert await repo.list_categories() == []
