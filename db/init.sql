-- =============================================================================
-- Sandboxed SQL & Data Analyst Agent — E-Commerce Schema, Deterministic Seed & Roles
-- =============================================================================

-- 1. Domain Tables (public schema)
CREATE TABLE IF NOT EXISTS public.users (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(160) NOT NULL UNIQUE,
    country VARCHAR(80) NOT NULL,
    city VARCHAR(80) NOT NULL,
    signup_date DATE NOT NULL,
    tier VARCHAR(16) NOT NULL CHECK (tier IN ('free', 'plus', 'vip')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.products (
    id SERIAL PRIMARY KEY,
    sku VARCHAR(32) NOT NULL UNIQUE,
    name VARCHAR(160) NOT NULL,
    category VARCHAR(80) NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    unit_cost NUMERIC(10, 2) NOT NULL CHECK (unit_cost >= 0),
    stock_quantity INTEGER NOT NULL CHECK (stock_quantity >= 0),
    rating NUMERIC(3, 2) NOT NULL CHECK (rating >= 0 AND rating <= 5),
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS public.orders (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES public.users(id),
    order_date TIMESTAMPTZ NOT NULL,
    status VARCHAR(24) NOT NULL CHECK (
        status IN ('pending', 'paid', 'shipped', 'delivered', 'cancelled', 'refunded')
    ),
    payment_method VARCHAR(24) NOT NULL CHECK (
        payment_method IN ('credit_card', 'paypal', 'apple_pay', 'bank_transfer')
    ),
    discount_amount NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (discount_amount >= 0),
    total_amount NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (total_amount >= 0)
);

CREATE TABLE IF NOT EXISTS public.order_items (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES public.products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0)
);

-- Indexes for analytical queries
CREATE INDEX IF NOT EXISTS idx_orders_user_id ON public.orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_order_date ON public.orders(order_date);
CREATE INDEX IF NOT EXISTS idx_orders_status ON public.orders(status);
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON public.order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_product_id ON public.order_items(product_id);
CREATE INDEX IF NOT EXISTS idx_products_category ON public.products(category);
CREATE INDEX IF NOT EXISTS idx_users_country ON public.users(country);
CREATE INDEX IF NOT EXISTS idx_users_tier ON public.users(tier);

-- 2. Isolated Telemetry Schema
CREATE SCHEMA IF NOT EXISTS telemetry;

CREATE TABLE IF NOT EXISTS telemetry.query_logs (
    id SERIAL PRIMARY KEY,
    user_prompt TEXT NOT NULL,
    generated_sql TEXT,
    validated_sql TEXT,
    status VARCHAR(32) NOT NULL,
    error_message TEXT,
    retries INTEGER NOT NULL DEFAULT 0,
    rows_returned INTEGER,
    execution_time_ms NUMERIC(10, 2),
    total_latency_ms NUMERIC(10, 2) NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    model_name VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Deterministic Seed Data (no random() calls for 100% reproducibility)

-- 3a. 60 Users across 6 countries & 3 tiers
INSERT INTO public.users (full_name, email, country, city, signup_date, tier)
SELECT
    first_names[1 + ((gs - 1) % 20)] || ' ' || last_names[1 + (((gs - 1) * 7) % 20)] AS full_name,
    'user' || gs || '@example.com' AS email,
    countries[1 + ((gs - 1) % 6)] AS country,
    cities[1 + ((gs - 1) % 6)] AS city,
    DATE '2024-01-05' + ((gs * 9) % 680) AS signup_date,
    CASE
        WHEN gs % 6 = 0 THEN 'vip'
        WHEN gs % 3 = 0 THEN 'plus'
        ELSE 'free'
    END AS tier
FROM generate_series(1, 60) AS gs
CROSS JOIN (
    SELECT
        ARRAY[
            'Aarav', 'Emma', 'Liam', 'Sophia', 'Noah',
            'Olivia', 'Ethan', 'Maya', 'Lucas', 'Chloe',
            'Rohan', 'Hannah', 'Oliver', 'Zoe', 'Mateo',
            'Aria', 'Daniel', 'Nora', 'Kabir', 'Elena'
        ] AS first_names,
        ARRAY[
            'Sharma', 'Johnson', 'Mueller', 'Patel', 'Smith',
            'Brown', 'Singh', 'Williams', 'Weber', 'Taylor',
            'Gupta', 'Martin', 'Wilson', 'Clark', 'Chen',
            'Verma', 'Anderson', 'Walker', 'Nair', 'Scott'
        ] AS last_names,
        ARRAY['United States', 'United Kingdom', 'Germany', 'Canada', 'India', 'Australia'] AS countries,
        ARRAY['New York', 'London', 'Berlin', 'Toronto', 'Bengaluru', 'Sydney'] AS cities
) AS meta
ON CONFLICT (email) DO NOTHING;

-- 3b. 60 Products across 6 categories (10 named items per category)
INSERT INTO public.products (sku, name, category, unit_price, unit_cost, stock_quantity, rating, is_active)
VALUES
    -- Electronics (10)
    ('ELEC-001', 'Noise-Cancelling Headphones Pro', 'Electronics', 249.99, 130.00, 42, 4.75, TRUE),
    ('ELEC-002', 'USB-C 4K Docking Station', 'Electronics', 149.50, 72.00, 18, 4.55, TRUE),
    ('ELEC-003', 'Mechanical Tactile Keyboard', 'Electronics', 129.00, 58.00, 65, 4.80, TRUE),
    ('ELEC-004', 'Ergonomic Wireless Mouse', 'Electronics', 79.99, 31.00, 90, 4.60, TRUE),
    ('ELEC-005', '27-inch QHD IPS Monitor', 'Electronics', 329.00, 195.00, 11, 4.70, TRUE),
    ('ELEC-006', 'Portable SSD 2TB NVMe', 'Electronics', 179.00, 98.00, 34, 4.85, TRUE),
    ('ELEC-007', 'GaN 100W Fast Charger', 'Electronics', 59.00, 22.00, 110, 4.50, TRUE),
    ('ELEC-008', 'Webcam 1080p Studio', 'Electronics', 89.00, 39.00, 0, 4.25, TRUE),
    ('ELEC-009', 'Bluetooth Smart Speaker', 'Electronics', 99.00, 44.00, 28, 4.35, TRUE),
    ('ELEC-010', 'E-Ink Note Tablet 10"', 'Electronics', 399.00, 230.00, 7, 4.65, TRUE),

    -- Home & Kitchen (10)
    ('HOME-001', 'Precision Pour-Over Kettle', 'Home & Kitchen', 68.00, 27.00, 52, 4.70, TRUE),
    ('HOME-002', 'Cast Iron Dutch Oven 5Qt', 'Home & Kitchen', 115.00, 51.00, 23, 4.90, TRUE),
    ('HOME-003', 'HEPA Air Purifier Compact', 'Home & Kitchen', 159.00, 79.00, 14, 4.60, TRUE),
    ('HOME-004', 'Bamboo Cutting Board Set', 'Home & Kitchen', 34.99, 12.50, 88, 4.45, TRUE),
    ('HOME-005', 'Espresso Burr Grinder', 'Home & Kitchen', 139.00, 64.00, 9, 4.75, TRUE),
    ('HOME-006', 'Linen Duvet Cover Queen', 'Home & Kitchen', 124.00, 52.00, 31, 4.55, TRUE),
    ('HOME-007', 'Chef Knife 8-inch Forged', 'Home & Kitchen', 89.50, 34.00, 40, 4.82, TRUE),
    ('HOME-008', 'Smart LED Desk Lamp', 'Home & Kitchen', 49.00, 19.00, 77, 4.40, TRUE),
    ('HOME-009', 'Insulated French Press', 'Home & Kitchen', 42.00, 16.00, 0, 4.30, TRUE),
    ('HOME-010', 'Ceramic Dinnerware 12-Piece', 'Home & Kitchen', 96.00, 41.00, 19, 4.50, TRUE),

    -- Apparel (10)
    ('APPR-001', 'Merino Wool Crewneck Sweater', 'Apparel', 98.00, 39.00, 45, 4.72, TRUE),
    ('APPR-002', 'Waterproof Packable Rain Jacket', 'Apparel', 135.00, 56.00, 29, 4.65, TRUE),
    ('APPR-003', 'Organic Cotton Oxford Shirt', 'Apparel', 64.00, 24.00, 68, 4.48, TRUE),
    ('APPR-004', 'Stretch Chino Trousers', 'Apparel', 78.00, 29.00, 54, 4.52, TRUE),
    ('APPR-005', 'Heavyweight Fleece Hoodie', 'Apparel', 72.00, 27.00, 80, 4.68, TRUE),
    ('APPR-006', 'Trail Running Socks 3-Pack', 'Apparel', 26.00, 8.00, 140, 4.80, TRUE),
    ('APPR-007', 'Cashmere Knit Beanie', 'Apparel', 45.00, 17.00, 12, 4.60, TRUE),
    ('APPR-008', 'Tailored Linen Blazer', 'Apparel', 165.00, 71.00, 16, 4.42, FALSE),
    ('APPR-009', 'Everyday Leather Belt', 'Apparel', 48.00, 16.50, 62, 4.55, TRUE),
    ('APPR-010', 'Thermal Base Layer Top', 'Apparel', 54.00, 20.00, 37, 4.63, TRUE),

    -- Sports & Outdoors (10)
    ('SPRT-001', 'Carbon Trekking Poles Pair', 'Sports & Outdoors', 84.00, 35.00, 33, 4.74, TRUE),
    ('SPRT-002', 'Insulated Hydration Bottle 32oz', 'Sports & Outdoors', 36.00, 12.00, 125, 4.88, TRUE),
    ('SPRT-003', 'Non-Slip Natural Yoga Mat', 'Sports & Outdoors', 69.00, 26.00, 48, 4.71, TRUE),
    ('SPRT-004', 'Ultralight 2-Person Tent', 'Sports & Outdoors', 229.00, 118.00, 8, 4.79, TRUE),
    ('SPRT-005', 'Adjustable Kettlebell 40lb', 'Sports & Outdoors', 149.00, 75.00, 15, 4.58, TRUE),
    ('SPRT-006', 'Polarized Cycling Sunglasses', 'Sports & Outdoors', 58.00, 19.00, 61, 4.46, TRUE),
    ('SPRT-007', 'Waterproof Dry Bag 20L', 'Sports & Outdoors', 29.00, 9.50, 95, 4.53, TRUE),
    ('SPRT-008', 'Resistance Bands Pro Kit', 'Sports & Outdoors', 39.00, 13.00, 83, 4.62, TRUE),
    ('SPRT-009', 'GPS Multisport Watch', 'Sports & Outdoors', 289.00, 160.00, 10, 4.81, TRUE),
    ('SPRT-010', 'Compact Camp Stove', 'Sports & Outdoors', 52.00, 21.00, 0, 4.44, TRUE),

    -- Books (10)
    ('BOOK-001', 'Designing Data-Intensive Systems', 'Books', 46.00, 18.00, 74, 4.95, TRUE),
    ('BOOK-002', 'Distributed Systems Patterns', 'Books', 42.00, 16.00, 58, 4.82, TRUE),
    ('BOOK-003', 'Applied Statistical Learning', 'Books', 54.00, 22.00, 39, 4.76, TRUE),
    ('BOOK-004', 'The Pragmatic Engineering Guide', 'Books', 38.00, 14.00, 85, 4.84, TRUE),
    ('BOOK-005', 'Modern PostgreSQL Internals', 'Books', 49.00, 19.00, 44, 4.89, TRUE),
    ('BOOK-006', 'Product Strategy Playbook', 'Books', 32.00, 11.00, 63, 4.41, TRUE),
    ('BOOK-007', 'Clean API Architecture', 'Books', 41.00, 15.50, 51, 4.67, TRUE),
    ('BOOK-008', 'Visualizing Quantitative Data', 'Books', 44.00, 17.00, 27, 4.73, TRUE),
    ('BOOK-009', 'Intro to Causal Inference', 'Books', 52.00, 21.00, 13, 4.68, TRUE),
    ('BOOK-010', 'Reliability Engineering Handbook', 'Books', 47.00, 18.50, 36, 4.78, TRUE),

    -- Beauty & Personal Care (10)
    ('BEAU-001', 'Vitamin C Brightening Serum', 'Beauty & Personal Care', 38.00, 11.00, 92, 4.66, TRUE),
    ('BEAU-002', 'Mineral Sunscreen SPF 50', 'Beauty & Personal Care', 28.00, 8.50, 118, 4.74, TRUE),
    ('BEAU-003', 'Barrier Repair Ceramide Cream', 'Beauty & Personal Care', 34.00, 10.50, 76, 4.81, TRUE),
    ('BEAU-004', 'Sonic Electric Toothbrush', 'Beauty & Personal Care', 89.00, 36.00, 30, 4.69, TRUE),
    ('BEAU-005', 'Botanical Scalp Hair Oil', 'Beauty & Personal Care', 31.00, 9.50, 64, 4.49, TRUE),
    ('BEAU-006', 'Gentle Amino Acid Cleanser', 'Beauty & Personal Care', 24.00, 7.00, 105, 4.61, TRUE),
    ('BEAU-007', 'Ionic Travel Hair Dryer', 'Beauty & Personal Care', 112.00, 48.00, 17, 4.54, TRUE),
    ('BEAU-008', 'Hyaluronic Hydration Mist', 'Beauty & Personal Care', 26.00, 7.50, 84, 4.38, TRUE),
    ('BEAU-009', 'Stainless Safety Razor Kit', 'Beauty & Personal Care', 44.00, 15.00, 46, 4.72, TRUE),
    ('BEAU-010', 'Overnight Peptide Lip Mask', 'Beauty & Personal Care', 22.00, 6.00, 6, 4.77, TRUE)
ON CONFLICT (sku) DO NOTHING;

-- 3c. 200 Deterministic Orders (Jan 2025 – Jun 2026)
INSERT INTO public.orders (user_id, order_date, status, payment_method, discount_amount, total_amount)
SELECT
    1 + ((gs * 7) % 60) AS user_id,
    TIMESTAMPTZ '2025-01-03 09:15:00+00' + ((gs * 65) || ' hours')::INTERVAL AS order_date,
    CASE
        WHEN gs % 20 = 0 THEN 'refunded'
        WHEN gs % 15 = 0 THEN 'cancelled'
        WHEN gs % 12 = 0 THEN 'pending'
        WHEN gs % 7 = 0 THEN 'shipped'
        WHEN gs % 5 = 0 THEN 'paid'
        ELSE 'delivered'
    END AS status,
    CASE gs % 4
        WHEN 0 THEN 'credit_card'
        WHEN 1 THEN 'paypal'
        WHEN 2 THEN 'apple_pay'
        ELSE 'bank_transfer'
    END AS payment_method,
    CASE
        WHEN gs % 6 = 0 THEN 20.00
        WHEN gs % 4 = 0 THEN 10.00
        ELSE 0.00
    END AS discount_amount,
    0.00 AS total_amount
FROM generate_series(1, 200) AS gs;

-- 3d. Deterministic Order Items (1 to 3 items per order -> 400+ rows)
INSERT INTO public.order_items (order_id, product_id, quantity, unit_price)
SELECT
    o.id AS order_id,
    p.id AS product_id,
    1 + ((o.id + slot.idx) % 3) AS quantity,
    p.unit_price
FROM public.orders AS o
CROSS JOIN generate_series(0, 2) AS slot(idx)
JOIN public.products AS p
    ON p.id = 1 + (((o.id * 11) + (slot.idx * 17)) % 60)
WHERE slot.idx < (1 + (o.id % 3));

-- 3e. Recompute authoritative order totals from order_items minus discount
UPDATE public.orders AS o
SET total_amount = GREATEST(
    0.00,
    COALESCE(sub.gross_total, 0.00) - o.discount_amount
)
FROM (
    SELECT
        order_id,
        SUM(quantity * unit_price) AS gross_total
    FROM public.order_items
    GROUP BY order_id
) AS sub
WHERE o.id = sub.order_id;

-- 4. Least-Privilege Read-Only Role for the SQL Agent
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analyst_ro') THEN
        CREATE ROLE analyst_ro
            WITH LOGIN PASSWORD 'analyst_ro_password'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE ecommerce TO analyst_ro;
GRANT USAGE ON SCHEMA public TO analyst_ro;
GRANT SELECT ON public.users, public.products, public.orders, public.order_items TO analyst_ro;

-- Ensure telemetry is completely isolated from the analyst role
REVOKE ALL ON SCHEMA telemetry FROM PUBLIC, analyst_ro;

-- Role-level defense in depth: read-only transactions + strict 5-second query timeout
ALTER ROLE analyst_ro SET default_transaction_read_only = on;
ALTER ROLE analyst_ro SET statement_timeout = '5s';
ALTER ROLE analyst_ro SET lock_timeout = '1s';
ALTER ROLE analyst_ro SET idle_in_transaction_session_timeout = '10s';
