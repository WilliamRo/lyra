"""Frozen DDL for the v74 migration and offline rollback."""

ENTRIES = """CREATE TABLE IF NOT EXISTS calendar_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('event','errand')),
  scope TEXT NOT NULL CHECK (scope IN ('personal','lyra')),
  locked INTEGER NOT NULL CHECK (locked IN (0,1)),
  title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 160 AND trim(title)=title
    AND instr(title,char(0))=0 AND title NOT GLOB ('*[' || char(1) || '-' || char(31) || char(127) || '-' || char(159) || ']*')),
  notes TEXT NOT NULL DEFAULT '' CHECK (length(notes)<=2000),
  day_date TEXT NOT NULL CHECK (date(day_date,'+0 days') IS day_date),
  start_minute INTEGER,
  end_minute INTEGER,
  timezone TEXT NOT NULL CHECK (length(timezone)>0),
  start_at REAL,
  end_at REAL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
  done_at REAL,
  cancelled_at REAL,
  created_by INTEGER NOT NULL REFERENCES principals(id),
  updated_by INTEGER NOT NULL REFERENCES principals(id),
  source_conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
  source_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  source_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  last_move_by INTEGER REFERENCES principals(id),
  last_move_from_day TEXT,
  last_move_from_start INTEGER,
  last_move_from_end INTEGER,
  last_move_from_timezone TEXT,
  last_move_reason TEXT NOT NULL DEFAULT '' CHECK (length(last_move_reason)<=240),
  last_move_at REAL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version>=1),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  CHECK ((kind='event' AND typeof(start_minute)='integer' AND typeof(end_minute)='integer'
          AND start_minute BETWEEN 0 AND 1439 AND end_minute BETWEEN start_minute+1 AND 1440
          AND typeof(start_at)='real' AND typeof(end_at)='real' AND end_at>start_at)
      OR (kind='errand' AND start_minute IS NULL AND end_minute IS NULL AND start_at IS NULL AND end_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_calendar_day ON calendar_entries(day_date, start_minute, id);
CREATE INDEX IF NOT EXISTS ix_calendar_start ON calendar_entries(start_at, id);
CREATE INDEX IF NOT EXISTS ix_calendar_end ON calendar_entries(end_at);
CREATE INDEX IF NOT EXISTS ix_calendar_open_errands ON calendar_entries(day_date, id)
  WHERE kind='errand' AND status='open';

"""
