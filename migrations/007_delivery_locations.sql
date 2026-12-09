CREATE TABLE IF NOT EXISTS delivery_locations(
  order_id INTEGER PRIMARY KEY REFERENCES assignments(order_id) ON DELETE CASCADE,
  latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
  longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180),
  accuracy_m REAL CHECK(accuracy_m IS NULL OR accuracy_m BETWEEN 0 AND 10000),
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
