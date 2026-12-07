-- Customer address, verified review, and support-request storage.
CREATE TABLE IF NOT EXISTS addresses(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  pg_name TEXT NOT NULL,
  room TEXT NOT NULL,
  floor TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL,
  landmark TEXT NOT NULL DEFAULT '',
  contact_phone TEXT NOT NULL DEFAULT '',
  is_default INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS addresses_user_idx ON addresses(user_id,is_default,id);
CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE,
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Published','Rejected')),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id,food_id,order_id)
);
CREATE INDEX IF NOT EXISTS reviews_food_status_idx ON reviews(food_id,status,created_at);
CREATE TABLE IF NOT EXISTS support_tickets(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  order_id INTEGER REFERENCES orders(id),
  subject TEXT NOT NULL,
  message TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Open' CHECK(status IN ('Open','In progress','Resolved','Closed')),
  admin_reply TEXT NOT NULL DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS support_tickets_user_idx ON support_tickets(user_id,created_at);
