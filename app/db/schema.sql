-- Saudagar schema (build prompt §3). Every table carries shop_id so this could
-- serve multiple shops later, even though this assignment runs one shop = one
-- Telegram chat.

CREATE TABLE IF NOT EXISTS shops (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  gstin TEXT,
  address TEXT,
  telegram_chat_id INTEGER UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  name TEXT NOT NULL,               -- "Aashirvaad Atta 5kg", "Sugar (loose)"
  brand TEXT,
  hsn_code TEXT NOT NULL,
  unit TEXT NOT NULL CHECK (unit IN ('kg','g','l','ml','packet','dozen','piece')),
  is_loose BOOLEAN NOT NULL DEFAULT 0,
  gst_rate NUMERIC NOT NULL,        -- 0, 5, 12, 18 ...
  cost_price NUMERIC NOT NULL,      -- what the shop paid, ex-GST
  mrp NUMERIC NOT NULL,             -- GST-INCLUSIVE sell price, per unit
  qty_on_hand NUMERIC NOT NULL DEFAULT 0,
  reorder_level NUMERIC NOT NULL DEFAULT 0,
  UNIQUE(shop_id, name)
);

-- Append-only audit trail; qty_on_hand is only ever changed alongside a row here.
CREATE TABLE IF NOT EXISTS stock_movements (
  id TEXT PRIMARY KEY,
  product_id TEXT NOT NULL REFERENCES products(id),
  delta NUMERIC NOT NULL,            -- +ve = receipt, -ve = sale/adjustment
  reason TEXT NOT NULL,              -- 'receive_stock' | 'bill_finalize' | 'adjustment'
  ref_id TEXT,                       -- bill id or receipt id
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stock_movements_product ON stock_movements(product_id);

-- The in-progress cart; only this is mutable pre-finalize.
CREATE TABLE IF NOT EXISTS draft_bills (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  chat_id INTEGER NOT NULL,
  customer_name TEXT,                -- nullable = walk-in
  payment_mode TEXT,                 -- 'cash'|'upi'|'card'|'khata', can be set late
  payment_ref TEXT,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','finalized','cancelled')),
  created_at TEXT NOT NULL,
  finalized_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_draft_bills_chat ON draft_bills(chat_id, status);

CREATE TABLE IF NOT EXISTS draft_bill_items (
  id TEXT PRIMARY KEY,
  draft_bill_id TEXT NOT NULL REFERENCES draft_bills(id),
  product_id TEXT NOT NULL REFERENCES products(id),
  qty NUMERIC NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_draft_bill_items_bill ON draft_bill_items(draft_bill_id);

-- Immutable once written; created only by finalize_bill.
CREATE TABLE IF NOT EXISTS bills (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  invoice_no INTEGER NOT NULL,        -- sequential per shop
  draft_bill_id TEXT REFERENCES draft_bills(id),
  customer_name TEXT,
  subtotal_taxable NUMERIC NOT NULL,
  total_cgst NUMERIC NOT NULL,
  total_sgst NUMERIC NOT NULL,
  round_off NUMERIC NOT NULL DEFAULT 0,
  grand_total NUMERIC NOT NULL,
  payment_mode TEXT NOT NULL,
  payment_ref TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(shop_id, invoice_no)
);
CREATE INDEX IF NOT EXISTS idx_bills_shop_created ON bills(shop_id, created_at);

-- Snapshot values at sale time — never re-derive from products later.
CREATE TABLE IF NOT EXISTS bill_items (
  id TEXT PRIMARY KEY,
  bill_id TEXT NOT NULL REFERENCES bills(id),
  product_name TEXT NOT NULL,
  hsn_code TEXT NOT NULL,
  qty NUMERIC NOT NULL,
  unit TEXT NOT NULL,
  mrp NUMERIC NOT NULL,
  taxable_value NUMERIC NOT NULL,
  gst_rate NUMERIC NOT NULL,
  cgst_amount NUMERIC NOT NULL,
  sgst_amount NUMERIC NOT NULL,
  line_total NUMERIC NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bill_items_bill ON bill_items(bill_id);

CREATE TABLE IF NOT EXISTS khata_customers (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  name TEXT NOT NULL,
  UNIQUE(shop_id, name)
);

-- Append-only; balance is always SUM(amount).
CREATE TABLE IF NOT EXISTS khata_ledger (
  id TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL REFERENCES khata_customers(id),
  amount NUMERIC NOT NULL,             -- +ve = charged to credit, -ve = payment received
  note TEXT,
  ref_bill_id TEXT REFERENCES bills(id),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_khata_ledger_customer ON khata_ledger(customer_id);

-- DURABLE, keyed by shop, NOT by conversation/thread.
CREATE TABLE IF NOT EXISTS shop_memory (
  shop_id TEXT NOT NULL REFERENCES shops(id),
  key TEXT NOT NULL,                   -- 'default_payment_mode' | 'default_atta_variant' | ...
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (shop_id, key)
);

-- Business-level idempotency (§7.5 / §6.5).
CREATE TABLE IF NOT EXISTS idempotency_keys (
  key TEXT PRIMARY KEY,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- Transport-level idempotency (§7.5 / §6.5).
CREATE TABLE IF NOT EXISTS seen_telegram_updates (
  update_id INTEGER PRIMARY KEY,
  processed_at TEXT NOT NULL
);
