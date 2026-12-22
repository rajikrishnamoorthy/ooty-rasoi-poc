-- File: structured/01_schema_and_seed.sql

CREATE TABLE kitchens (
    kitchen_id      VARCHAR(20) PRIMARY KEY,
    kitchen_name    VARCHAR(100) NOT NULL,
    cook_name       VARCHAR(100) NOT NULL,
    community       VARCHAR(50) NOT NULL CHECK (community IN ('Emerald Springs', 'Ruby Towers')),
    pickup_spot     VARCHAR(150) NOT NULL,
    latitude        DECIMAL(9,6) NOT NULL,
    longitude       DECIMAL(9,6) NOT NULL,
    contact_phone   VARCHAR(20) NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE delivery_executives (
    executive_id        VARCHAR(20) PRIMARY KEY,
    full_name           VARCHAR(100) NOT NULL,
    age                 INT NOT NULL,
    license_number      VARCHAR(30) NOT NULL,
    license_valid_until DATE NOT NULL,
    vehicle_type        VARCHAR(30) NOT NULL,
    vehicle_reg_no      VARCHAR(20) NOT NULL,
    approval_status     VARCHAR(20) NOT NULL CHECK (approval_status IN ('Pending', 'Approved', 'Rejected')),
    approved_by         VARCHAR(50),
    is_available        BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (approval_status != 'Approved' OR (age >= 18 AND vehicle_type = 'Two-Wheeler'))
);

CREATE TABLE listings (
    listing_id       VARCHAR(20) PRIMARY KEY,
    kitchen_id       VARCHAR(20) NOT NULL REFERENCES kitchens(kitchen_id),
    dish_name        VARCHAR(100) NOT NULL,
    unit_label       VARCHAR(30) NOT NULL,
    price_inr        DECIMAL(8,2) NOT NULL CHECK (price_inr > 0),
    app_sellable_qty INT NOT NULL CHECK (app_sellable_qty >= 0),
    remaining_qty    INT NOT NULL CHECK (remaining_qty >= 0 AND remaining_qty <= app_sellable_qty),
    ready_from       TIMESTAMP NOT NULL,
    listing_date     DATE NOT NULL,
    is_sold_out      BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE orders (
    order_id         VARCHAR(20) PRIMARY KEY,
    listing_id       VARCHAR(20) NOT NULL REFERENCES listings(listing_id),
    customer_name    VARCHAR(100) NOT NULL,
    delivery_address VARCHAR(255) NOT NULL,
    customer_lat     DECIMAL(9,6) NOT NULL,
    customer_lon     DECIMAL(9,6) NOT NULL,
    quantity         INT NOT NULL CHECK (quantity > 0),
    total_amount_inr DECIMAL(8,2) NOT NULL CHECK (total_amount_inr > 0),
    order_status     VARCHAR(25) NOT NULL CHECK (
                         order_status IN ('Pending', 'Ready for pickup', 'Picked up', 'Delivered', 'Cancelled')
                     ),
    executive_id     VARCHAR(20) REFERENCES delivery_executives(executive_id),
    ordered_at       TIMESTAMP NOT NULL,
    ready_at         TIMESTAMP,
    picked_up_at     TIMESTAMP,
    delivered_at     TIMESTAMP
    -- delivered_at NOT NULL intentionally omitted so ORD-106 tests SHACL anomaly detection
);

-- 1. Kitchens
INSERT INTO kitchens VALUES
('K-RUBY-01', 'Pongal Paati Kitchen', 'Jayanthi', 'Ruby Towers',     'Ruby Towers Block A Gate',      11.411800, 76.696200, '+91-98430-11001', TRUE),
('K-RUBY-02', 'Latha Home Kitchen',   'Latha',    'Ruby Towers',     'Ruby Towers Maintenance Hall',  11.411800, 76.696200, '+91-98430-11002', TRUE),
('K-EMER-01', 'Revathi Kitchen',      'Revathi',  'Emerald Springs', 'Row House 12, Emerald Springs', 11.410200, 76.695000, '+91-98430-22001', TRUE),
('K-EMER-02', 'Kavitha Kitchen',      'Kavitha',  'Emerald Springs', 'Row House 18, Emerald Springs', 11.410200, 76.695000, '+91-98430-22002', TRUE),
('K-EMER-03', 'Veena Kitchen',        'Veena',    'Emerald Springs', 'Row House 05, Emerald Springs', 11.410200, 76.695000, '+91-98430-22003', TRUE);

-- 2. Delivery Executives
INSERT INTO delivery_executives VALUES
('EX-01', 'Nila',    24, 'TN-43-20220019451', '2032-08-15', 'Two-Wheeler', 'TN-43-J-4821', 'Approved', 'Mani', TRUE),
('EX-02', 'Senthil', 29, 'TN-43-20180044120', '2029-03-20', 'Two-Wheeler', 'TN-43-K-1190', 'Approved', 'Mani', TRUE),
('EX-03', 'Arjun',   19, 'TN-43-20250088102', '2035-11-01', 'Two-Wheeler', 'TN-43-M-7704', 'Pending',  NULL,   FALSE),
('EX-04', 'Vikram',  17, 'TN-43-LEARNER-09',  '2027-01-15', 'Two-Wheeler', 'TN-43-N-2210', 'Rejected', 'Mani', FALSE);

-- 3. Listings (Saturday pre-launch distractor + Monday live batches)
INSERT INTO listings VALUES
('L-20261212-01', 'K-RUBY-01', 'Sweet Pongal',  'cup',    75.00,  0,  0, '2026-12-12 09:30:00', '2026-12-12', TRUE),
('L-20261214-01', 'K-RUBY-01', 'Sweet Pongal',  'cup',    75.00,  6,  2, '2026-12-14 09:30:00', '2026-12-14', FALSE),
('L-20261214-02', 'K-RUBY-02', 'Rava Laddu',    'piece',  30.00, 12,  6, '2026-12-14 10:00:00', '2026-12-14', FALSE),
('L-20261214-03', 'K-EMER-01', 'Murukku',       'packet', 60.00, 13,  5, '2026-12-14 10:30:00', '2026-12-14', FALSE),
('L-20261214-04', 'K-EMER-02', 'Lemon Rice',    'box',    85.00,  6,  4, '2026-12-14 11:00:00', '2026-12-14', FALSE),
('L-20261214-05', 'K-EMER-03', 'Garlic Powder', 'packet', 90.00, 13, 12, '2026-12-14 14:00:00', '2026-12-14', FALSE);

-- 4. Orders
INSERT INTO orders VALUES
('ORD-101', 'L-20261214-01', 'Anita''s Sister (Deepa)', 'House 14, Elk Hill Road, Ooty',   11.404500, 76.701000, 2, 150.00, 'Delivered',        'EX-01', '2026-12-14 09:15:00', '2026-12-14 09:40:00', '2026-12-14 10:12:00', '2026-12-14 10:24:00'),
('ORD-102', 'L-20261214-01', 'Karthik',                 'House 60, Fern Hill, Ooty',       11.401500, 76.683500, 2, 150.00, 'Picked up',        'EX-01', '2026-12-14 09:22:00', '2026-12-14 09:42:00', '2026-12-14 10:15:00', NULL),
('ORD-103', 'L-20261214-03', 'Priya',                   'House 22, Emerald Springs, Ooty', 11.410400, 76.695200, 3, 180.00, 'Ready for pickup', NULL,    '2026-12-14 09:50:00', '2026-12-14 10:10:00', NULL, NULL),
('ORD-104', 'L-20261214-04', 'Ramesh',                  'Flat 3B, Ruby Towers, Ooty',      11.411800, 76.696200, 2, 170.00, 'Ready for pickup', 'EX-02', '2026-12-14 10:05:00', '2026-12-14 10:18:00', NULL, NULL),
('ORD-105', 'L-20261214-02', 'Anita',                   'Flat 4A, Ruby Towers, Ooty',      11.411800, 76.696200, 6, 180.00, 'Pending',          NULL,    '2026-12-14 10:20:00', NULL, NULL, NULL),
('ORD-106', 'L-20261214-03', 'Suresh',                  'House 8, Charring Cross, Ooty',   11.409000, 76.699000, 5, 300.00, 'Delivered',        'EX-02', '2026-12-14 09:30:00', '2026-12-14 09:55:00', '2026-12-14 10:08:00', NULL),
('ORD-107', 'L-20261214-05', 'Deepak',                  'Flat 2C, Ruby Towers, Ooty',      11.411800, 76.696200, 1,  90.00, 'Pending',          NULL,    '2026-12-14 10:25:00', NULL, NULL, NULL);