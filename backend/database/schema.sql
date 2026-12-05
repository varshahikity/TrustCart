-- TrustCart schema, version 5
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone         TEXT,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('customer','seller','admin')),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS seller_profiles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    business_name       TEXT NOT NULL,
    address             TEXT NOT NULL,
    registration_number TEXT,
    business_details    TEXT,                 -- business type
    verification_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (verification_status IN ('pending','processing','review_required','approved',
                                       'rejected','corrections_requested','suspended')),
    verification_outcome TEXT
        CHECK (verification_outcome IS NULL OR verification_outcome IN
               ('matched','review_required','mismatch_detected','expired_document',
                'incomplete_documents','processing_failed')),
    ai_risk_level       TEXT CHECK (ai_risk_level IS NULL OR ai_risk_level IN ('low','needs_review','high')),
    admin_decision      TEXT,
    decision_reason     TEXT,
    reviewed_at         TEXT,
    match_percent       REAL,                 -- latest overall match score (0-100)
    gstin               TEXT,                 -- as entered by the seller (normalised)
    seller_role         TEXT,                 -- owner | authorized_representative | employee
    gst_status          TEXT,                 -- latest GST ownership outcome (advisory)
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS seller_documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id        INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
    category         TEXT NOT NULL,
    stored_path      TEXT NOT NULL,
    original_name    TEXT,
    attempt          INTEGER NOT NULL DEFAULT 1,
    is_current       INTEGER NOT NULL DEFAULT 1,
    extracted_text   TEXT,
    extracted_fields TEXT,                   -- JSON
    file_hash        TEXT NOT NULL,
    ocr_status       TEXT NOT NULL DEFAULT 'pending'
        CHECK (ocr_status IN ('pending','done','unreadable','unsupported','failed')),
    ocr_engine       TEXT,
    ocr_confidence   REAL,
    findings         TEXT,                   -- JSON list of notes for this document
    uploaded_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_docs_hash ON seller_documents(file_hash);
CREATE INDEX IF NOT EXISTS idx_docs_seller ON seller_documents(seller_id, is_current);

CREATE TABLE IF NOT EXISTS verification_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id   INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
    attempt     INTEGER NOT NULL,
    trigger     TEXT NOT NULL CHECK (trigger IN ('submission','resubmission','admin_rerun')),
    status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','completed','failed')),
    outcome     TEXT,
    risk_level  TEXT,
    match_percent REAL,
    decision    TEXT,                        -- auto_approved | manual_review | auto_rejected
    report      TEXT,                        -- JSON: fields, documents, warnings
    error       TEXT,
    triggered_by INTEGER REFERENCES users(id),
    started_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_seller ON verification_runs(seller_id, id);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, slug TEXT NOT NULL UNIQUE, description TEXT
);
INSERT OR IGNORE INTO categories (name, slug, description) VALUES
 ('Electronics','electronics','Gadgets, chargers and everyday tech'),
 ('Computer Accessories','computer-accessories','Keyboards, stands and desk essentials'),
 ('Home & Kitchen','home-kitchen','Kitchen, bath and living'),
 ('Fashion','fashion','Clothing and everyday wear'),
 ('Bags & Accessories','bags-accessories','Backpacks, wallets and travel gear'),
 ('Books & Stationery','books-stationery','Books, notebooks and writing');

CREATE TABLE IF NOT EXISTS products (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id   INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    description TEXT,
    category    TEXT NOT NULL,
    price       REAL NOT NULL CHECK (price >= 0),
    stock       INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    image_path  TEXT,                        -- 'static:images/..' or a path under uploads/product_images
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_products_seller ON products(seller_id);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);

CREATE TABLE IF NOT EXISTS cart_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, product_id)
);

-- One order per seller. Orders placed in one checkout share checkout_group.
CREATE TABLE IF NOT EXISTS orders (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id             TEXT NOT NULL UNIQUE,
    checkout_group        TEXT,
    customer_id           INTEGER NOT NULL REFERENCES users(id),
    seller_id             INTEGER NOT NULL REFERENCES seller_profiles(id),
    total_amount          REAL NOT NULL,
    delivery_name         TEXT NOT NULL,
    delivery_phone        TEXT NOT NULL,
    delivery_address      TEXT NOT NULL,
    payment_method        TEXT NOT NULL DEFAULT 'cod',
    status                TEXT NOT NULL DEFAULT 'placed'
        CHECK (status IN ('placed','confirmed','packing','packing_completed','ready_for_delivery',
                          'delivered','mismatch_reported','cancelled')),
    packed_at             TEXT,
    customer_confirmed_at TEXT,
    cancelled_at          TEXT,
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_seller ON orders(seller_id);

CREATE TABLE IF NOT EXISTS order_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id     INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id   INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_name TEXT NOT NULL,
    unit_price   REAL NOT NULL,
    quantity     INTEGER NOT NULL CHECK (quantity > 0),
    subtotal     REAL NOT NULL,
    packed       INTEGER NOT NULL DEFAULT 0,     -- packing checklist tick
    packed_at    TEXT
);

-- Packing record / status timeline
CREATE TABLE IF NOT EXISTS order_status_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    changed_by  INTEGER REFERENCES users(id),
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS order_verification_tokens (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id         INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    token_hash       TEXT NOT NULL UNIQUE,      -- SHA-256 of the random token
    qr_path          TEXT,                      -- QR PNG under uploads/qr_codes
    active           INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at       TEXT,
    revoked_reason   TEXT,
    last_verified_at TEXT,
    verify_count     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS verification_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    event_type    TEXT NOT NULL,   -- qr_generated, qr_revoked, scan_valid, scan_unknown, scan_revoked,
                                   -- scan_wrong_customer, scan_rejected, confirmed, mismatch_reported
    detail        TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_order ON verification_events(order_id);

CREATE TABLE IF NOT EXISTS mismatch_reports (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id         INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    customer_id      INTEGER NOT NULL REFERENCES users(id),
    category         TEXT NOT NULL CHECK (category IN ('wrong_product','incorrect_quantity','seller_details_mismatch',
                         'package_info_mismatch','suspected_counterfeit','damaged_package','other')),
    description      TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'submitted'
        CHECK (status IN ('submitted','under_review','resolved','dismissed')),
    resolution_notes TEXT,
    reviewed_by      INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_reports_order ON mismatch_reports(order_id);

CREATE TABLE IF NOT EXISTS report_evidence (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id     INTEGER NOT NULL REFERENCES mismatch_reports(id) ON DELETE CASCADE,
    stored_path   TEXT NOT NULL,
    original_name TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message    TEXT NOT NULL,
    link       TEXT,
    is_read    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, is_read);

CREATE TABLE IF NOT EXISTS admin_audit_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id    INTEGER NOT NULL REFERENCES users(id),
    action      TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id   INTEGER,
    metadata    TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Problems with scanning a package QR code (wrong, missing or misleading code)
CREATE TABLE IF NOT EXISTS qr_issue_reports (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id      INTEGER NOT NULL REFERENCES users(id),
    order_id         INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    issue_type       TEXT NOT NULL CHECK (issue_type IN ('no_qr_found','qr_unreadable','wrong_website',
                         'code_not_recognised','belongs_to_other','misleading_label','other')),
    description      TEXT NOT NULL,
    scan_detail      TEXT,                   -- short, non-sensitive note on what the scanner saw
    evidence_path    TEXT,
    status           TEXT NOT NULL DEFAULT 'submitted'
        CHECK (status IN ('submitted','under_review','resolved','dismissed')),
    resolution_notes TEXT,
    reviewed_by      INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_qrissue_customer ON qr_issue_reports(customer_id);

-- Official GST record for a seller's GSTIN: entered by an administrator from the official taxpayer search,
-- or fetched through an authorised API. Kept with its source and time so every finding can be checked.
CREATE TABLE IF NOT EXISTS gst_official_records (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id         INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
    gstin             TEXT NOT NULL,
    legal_name        TEXT,
    trade_name        TEXT,
    constitution      TEXT,
    principal_address TEXT,
    state             TEXT,
    status            TEXT,                 -- Active, Cancelled, Suspended, ...
    registration_date TEXT,
    source            TEXT NOT NULL CHECK (source IN ('admin_entry','api')),
    source_name       TEXT,
    source_url        TEXT,
    note              TEXT,
    entered_by        INTEGER REFERENCES users(id),
    is_current        INTEGER NOT NULL DEFAULT 1,
    retrieved_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gstrec_seller ON gst_official_records(seller_id, is_current);

-- Every GST ownership evaluation, with its full report (kept for history)
CREATE TABLE IF NOT EXISTS gst_checks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    seller_id        INTEGER NOT NULL REFERENCES seller_profiles(id) ON DELETE CASCADE,
    gstin            TEXT,
    ownership_status TEXT NOT NULL,
    trigger          TEXT NOT NULL,         -- submission, resubmission, admin_rerun, official_record, api_lookup, recheck
    official_record_id INTEGER REFERENCES gst_official_records(id),
    report           TEXT NOT NULL,         -- JSON
    triggered_by     INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gstchk_seller ON gst_checks(seller_id, id);

INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', '5');
