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

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);
ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS seller_id TEXT REFERENCES accounts (id);
ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'available'
    CHECK (status IN ('available', 'sold'));

ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS photo_jpeg BYTEA;
ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS checks JSONB NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts (id),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_account_expiry_idx ON sessions (account_id, expires_at);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL UNIQUE REFERENCES catalog_items (id),
    buyer_id TEXT NOT NULL REFERENCES accounts (id),
    price INTEGER NOT NULL CHECK (price > 0),
    purchased_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
