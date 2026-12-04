CREATE TABLE IF NOT EXISTS bot_state_chunks (
  seq INTEGER PRIMARY KEY,
  payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_state_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  updated_at TEXT NOT NULL,
  chunk_count INTEGER NOT NULL
);