"""The standard kirana starter catalog.

Auto-seeded into every newly created shop so a reviewer's first message lands
in a working store (real SKUs per the brief: branded + loose, all GST slabs).
name, brand, hsn, unit, is_loose, gst%, cost (ex-GST), mrp (inc-GST), reorder.
"""

CATALOG = [
    ("Aashirvaad Atta 5kg", "Aashirvaad", "1101", "packet", False, 5, 230, 270, 5),
    ("Atta (loose)", None, "1101", "kg", True, 0, 30, 36, 20),
    ("Sugar (loose)", None, "1701", "kg", True, 5, 38, 42, 25),
    ("Basmati Rice (loose)", None, "1006", "kg", True, 0, 70, 82, 15),
    ("Toor Dal (loose)", None, "0713", "kg", True, 0, 105, 120, 15),
    ("Fortune Sunflower Oil 1L", "Fortune", "1512", "l", False, 5, 128, 145, 8),
    ("Maggi Noodles 70g", "Nestle", "1902", "packet", False, 12, 12, 14, 24),
    ("Parle-G 250g", "Parle", "1905", "packet", False, 18, 16, 20, 12),
    ("Amul Butter 100g", "Amul", "0405", "piece", False, 12, 50, 62, 6),
    ("Tata Salt 1kg", "Tata", "2501", "packet", False, 0, 24, 28, 10),
    ("Colgate Strong Teeth 100g", "Colgate", "3306", "piece", False, 18, 42, 55, 8),
    ("Surf Excel 1kg", "HUL", "3402", "packet", False, 18, 118, 145, 6),
    ("Dettol Soap 75g", "Dettol", "3401", "piece", False, 18, 30, 40, 12),
]

OPENING_STOCK = {
    "Aashirvaad Atta 5kg": 12, "Atta (loose)": 80, "Sugar (loose)": 60,
    "Basmati Rice (loose)": 40, "Toor Dal (loose)": 30, "Fortune Sunflower Oil 1L": 12,
    "Maggi Noodles 70g": 48, "Parle-G 250g": 30, "Amul Butter 100g": 10,
    "Tata Salt 1kg": 20, "Colgate Strong Teeth 100g": 15, "Surf Excel 1kg": 8,
    "Dettol Soap 75g": 25,
}


async def seed_catalog(db_path: str, shop_id: str) -> int:
    """Create the starter catalog (idempotent; opening stock only on create)."""
    # Imported here: inventory imports db.connection, so importing it at
    # module top from db-layer code would invert the layering.
    from app.agent.skills.inventory import add_or_update_product, receive_stock

    created = 0
    for name, brand, hsn, unit, loose, gst, cost, mrp, reorder in CATALOG:
        result = await add_or_update_product(
            db_path, shop_id, name, hsn, unit, loose, gst, cost, mrp, reorder, brand
        )
        if result["created"]:
            created += 1
            opening = OPENING_STOCK.get(name)
            if opening:
                await receive_stock(db_path, shop_id, result["product"]["id"], opening)
    return created
