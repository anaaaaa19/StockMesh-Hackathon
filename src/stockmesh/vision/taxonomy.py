"""Canonical mapping between public visual grocery datasets and StockMesh kirana categories."""

from __future__ import annotations

# Freiburg Groceries 25 classes -> StockMesh kirana categories
FREIBURG_TO_KIRANA: dict[str, dict[str, str]] = {
    "BEANS": {"category": "staples", "display": "Pulses & Canned Beans", "unit": "packet"},
    "CAKE": {"category": "biscuits", "display": "Bakery, Cakes & Biscuits", "unit": "packet"},
    "CANDY": {"category": "chocolates", "display": "Sweets & Candy", "unit": "packet"},
    "CEREAL": {"category": "instant_food", "display": "Breakfast Cereal & Oats", "unit": "box"},
    "CHIPS": {"category": "snacks", "display": "Chips & Savoury Snacks", "unit": "packet"},
    "CHOCOLATE": {"category": "chocolates", "display": "Chocolates & Confectionery", "unit": "bar"},
    "COFFEE": {"category": "beverages", "display": "Coffee", "unit": "jar"},
    "CORN": {"category": "staples", "display": "Sweet Corn & Grains", "unit": "packet"},
    "FISH": {"category": "instant_food", "display": "Packaged Seafood / Tins", "unit": "tin"},
    "FLOUR": {"category": "staples", "display": "Atta & Flour", "unit": "kg"},
    "HONEY": {"category": "staples", "display": "Honey & Spreads", "unit": "jar"},
    "JAM": {"category": "instant_food", "display": "Jam & Preserves", "unit": "jar"},
    "JUICE": {"category": "beverages", "display": "Fruit Juice & Tetra Packs", "unit": "bottle"},
    "MILK": {"category": "dairy", "display": "Milk & Dairy Packs", "unit": "packet"},
    "NUTS": {"category": "snacks", "display": "Dry Fruits & Nuts", "unit": "packet"},
    "OIL": {"category": "oil", "display": "Cooking Oil", "unit": "l"},
    "PASTA": {"category": "instant_food", "display": "Pasta, Noodles & Vermicelli", "unit": "packet"},
    "RICE": {"category": "staples", "display": "Rice & Grains", "unit": "kg"},
    "SODA": {"category": "beverages", "display": "Cold Drinks & Soda", "unit": "bottle"},
    "SPICES": {"category": "spices", "display": "Spices & Masala", "unit": "packet"},
    "SUGAR": {"category": "staples", "display": "Sugar & Sweeteners", "unit": "kg"},
    "TEA": {"category": "beverages", "display": "Tea Leaves & Bags", "unit": "packet"},
    "TOMATO_SAUCE": {"category": "instant_food", "display": "Ketchup & Sauces", "unit": "bottle"},
    "VINEGAR": {"category": "oil", "display": "Vinegar & Cooking Condiments", "unit": "bottle"},
    "WATER": {"category": "beverages", "display": "Packaged Drinking Water", "unit": "bottle"},
}

# GroceryStoreDataset coarse classes (MIT) -> StockMesh kirana categories
GROCERYSTORE_TO_KIRANA: dict[str, dict[str, str]] = {
    "JUICE": {"category": "beverages", "display": "Packaged Juice Carton", "unit": "bottle"},
    "MILK": {"category": "dairy", "display": "Packaged Milk", "unit": "packet"},
    "OAT-MILK": {"category": "dairy", "display": "Packaged Oat Milk", "unit": "packet"},
    "SOY-MILK": {"category": "dairy", "display": "Packaged Soy Milk", "unit": "packet"},
    "SOUR-MILK": {"category": "dairy", "display": "Buttermilk & Cultured Milk", "unit": "packet"},
    "SOUR-CREAM": {"category": "dairy", "display": "Cream & Dairy", "unit": "packet"},
    "YOGHURT": {"category": "dairy", "display": "Curd & Yoghurt Pack", "unit": "packet"},
    "OATGHURT": {"category": "dairy", "display": "Oat Yoghurt Pack", "unit": "packet"},
    "SOYGHURT": {"category": "dairy", "display": "Soy Yoghurt Pack", "unit": "packet"},
}

PRODUCE_CLASSES = {
    "APPLE", "AVOCADO", "BANANA", "KIWI", "LEMON", "LIME", "MANGO", "MELON",
    "NECTARINE", "ORANGE", "PAPAYA", "PASSION-FRUIT", "PEACH", "PEAR", "PINEAPPLE",
    "PLUM", "POMEGRANATE", "RED-GRAPEFRUIT", "SATSUMAS", "ASPARAGUS", "AUBERGINE",
    "CABBAGE", "CARROTS", "CUCUMBER", "GARLIC", "GINGER", "LEEK", "MUSHROOM",
    "ONION", "PEPPER", "POTATO", "RED-BEET", "TOMATO", "ZUCCHINI",
}

CUSTOM_KIRANA_CATEGORY_DEFAULTS: dict[str, str] = {
    "biscuits": "biscuits",
    "dairy": "dairy",
    "oil": "oil",
    "staples": "staples",
    "beverages": "beverages",
    "snacks": "snacks",
    "instant_food": "instant_food",
    "spices": "spices",
    "personal_care": "personal_care",
    "household": "household",
    "chocolates": "chocolates",
    "produce": "produce",
    "general": "general",
}


def map_class_to_kirana(raw_label: str) -> dict[str, str]:
    """Map a classifier output label (e.g. GroceryStore coarse class, Freiburg class, or custom) to StockMesh metadata."""
    upper = (raw_label or "").strip().upper()
    if upper in GROCERYSTORE_TO_KIRANA:
        info = GROCERYSTORE_TO_KIRANA[upper]
        return {
            "raw_label": raw_label,
            "category": info["category"],
            "display_label": info["display"],
            "suggested_unit": info["unit"],
        }
    if upper in FREIBURG_TO_KIRANA:
        info = FREIBURG_TO_KIRANA[upper]
        return {
            "raw_label": raw_label,
            "category": info["category"],
            "display_label": info["display"],
            "suggested_unit": info["unit"],
        }
    if upper in PRODUCE_CLASSES:
        return {
            "raw_label": raw_label,
            "category": "produce",
            "display_label": f"Fresh {raw_label.replace('-', ' ').title()}",
            "suggested_unit": "kg",
        }
    lower = (raw_label or "general").strip().lower().replace(" ", "_")
    cat = CUSTOM_KIRANA_CATEGORY_DEFAULTS.get(lower, lower or "general")
    return {
        "raw_label": raw_label or "general",
        "category": cat,
        "display_label": cat.replace("_", " ").title(),
        "suggested_unit": "packet",
    }
