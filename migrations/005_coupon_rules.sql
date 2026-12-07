-- Coupon expiry and optional single-customer restriction.
ALTER TABLE coupons ADD COLUMN expires_at TEXT;
ALTER TABLE coupons ADD COLUMN customer_id INTEGER REFERENCES users(id);
