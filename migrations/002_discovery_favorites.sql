-- Applied by app.apply_runtime_migrations() on startup for existing SQLite files.
-- Run once after 001_init.sql when managing the schema outside the application.
ALTER TABLE foods ADD COLUMN subcategory TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS favorites(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  food_id INTEGER NOT NULL REFERENCES foods(id) ON DELETE CASCADE,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(user_id, food_id)
);
