CREATE TABLE IF NOT EXISTS catalog_items (
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    price INTEGER NOT NULL CHECK (price BETWEEN 1 AND 100000000),
    origin TEXT NOT NULL CHECK (origin IN ('sample', 'listing')),
    attributes JSON NOT NULL
);
CREATE INDEX IF NOT EXISTS catalog_items_category_idx ON catalog_items (category);
