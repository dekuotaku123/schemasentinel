-- SchemaSentinel demo application: baseline schema (PostgreSQL 14+)
-- Synthetic. Not derived from any real system.

CREATE TYPE payment_method AS ENUM ('card', 'bank_transfer', 'wallet');

CREATE TABLE users (
    id          SERIAL PRIMARY KEY,
    email       VARCHAR(255) NOT NULL,
    full_name   VARCHAR(200) NOT NULL,
    bio         TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_users_email ON users (email);

CREATE TABLE orders (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users (id),
    total       NUMERIC(12, 2) NOT NULL DEFAULT 0,
    currency    CHAR(3) NOT NULL DEFAULT 'USD',
    notes       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE payments (
    id          SERIAL PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders (id),
    amount      NUMERIC(12, 2) NOT NULL,
    method      payment_method NOT NULL DEFAULT 'card',
    reference   VARCHAR(64),
    paid_at     TIMESTAMPTZ
);

CREATE TABLE audit_log (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER,
    action      VARCHAR(50) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
