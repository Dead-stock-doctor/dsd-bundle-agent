"""Canned bundles used when the model call fails or times out."""
from dsd_contracts import AgentTask

# at-risk category -> categories that pair with it in a meal kit, in preference order
CATEGORY_PAIRINGS: dict[str, list[str]] = {
    "dairy": ["bakery", "pantry", "produce"],
    "bakery": ["dairy", "pantry", "produce"],
    "produce": ["pantry", "dairy", "meat"],
    "meat": ["produce", "pantry", "bakery"],
    "seafood": ["produce", "pantry"],
    "ready_meals": ["beverages", "produce"],
    "pantry": ["dairy", "produce"],
}
DEFAULT_PAIRING = ["pantry", "produce", "bakery", "dairy"]


def canned_items(task: AgentTask, max_items: int = 3) -> list[str]:
    others = [s for s in task.stock if s.units > 0 and s.sku != task.batch.sku]
    items = [task.batch.sku]
    for cat in CATEGORY_PAIRINGS.get(task.batch.category, DEFAULT_PAIRING):
        pick = next((s for s in others if s.category == cat and s.sku not in items), None)
        if pick:
            items.append(pick.sku)
        if len(items) >= max_items:
            break
    if len(items) < 2 and others:  # nothing in a paired category: take any in-stock item
        items.append(others[0].sku)
    return items
