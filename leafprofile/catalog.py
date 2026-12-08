"""SQLite persistence for reference snapshots and immutable verdicts."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .matcher import Reference
from .samples import references


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, sketch TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS refs (
    id TEXT PRIMARY KEY, taxon TEXT NOT NULL, title TEXT NOT NULL,
    sketch TEXT NOT NULL, case_id TEXT UNIQUE REFERENCES cases(id)
);
CREATE TABLE IF NOT EXISTS cabinets (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cabinet_refs (
    cabinet_id TEXT NOT NULL REFERENCES cabinets(id) ON DELETE CASCADE,
    ref_id TEXT NOT NULL REFERENCES refs(id) ON DELETE CASCADE,
    PRIMARY KEY (cabinet_id, ref_id)
);
CREATE TABLE IF NOT EXISTS verdicts (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
    created_at TEXT NOT NULL, result TEXT NOT NULL, reference_ids TEXT NOT NULL,
    scope TEXT
);
CREATE INDEX IF NOT EXISTS verdicts_case ON verdicts(case_id);
"""

# Two touring cabinets share the same taxon names but each keeps its own set of
# original reference drawings. Stable ids keep re-runs of the seed idempotent.
SEED_CABINETS = (
    ("cabinet-a", "林缘细叶主题柜"),
    ("cabinet-b", "灌丛阔叶主题柜"),
)

ALL_LIBRARY_SCOPE = {"mode": "all", "cabinets": []}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(verdicts)")}
            if "scope" not in columns:
                db.execute("ALTER TABLE verdicts ADD COLUMN scope TEXT")
            db.executemany(
                "INSERT OR IGNORE INTO refs VALUES (?, ?, ?, ?, NULL)",
                [(ref["id"], ref["taxon"], ref["title"], encode(ref["sketch"])) for ref in references()],
            )
            for cabinet_id, title in SEED_CABINETS:
                db.execute("INSERT OR IGNORE INTO cabinets (id, title, created_at) VALUES (?, ?, ?)",
                           (cabinet_id, title, now()))
            db.executemany(
                "INSERT OR IGNORE INTO cabinet_refs (cabinet_id, ref_id) VALUES (?, ?)",
                [("cabinet-a" if ref["id"].endswith("-1") else "cabinet-b", ref["id"])
                 for ref in references()],
            )

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def snapshot(self, cabinet_ids=None):
        """References available to a judgement; None means the whole library."""
        with self.connection() as db:
            if cabinet_ids is None:
                rows = db.execute("SELECT * FROM refs ORDER BY id")
            else:
                if not cabinet_ids:
                    return []
                placeholders = ",".join("?" * len(cabinet_ids))
                rows = db.execute(f"""
                    SELECT DISTINCT refs.* FROM refs
                    JOIN cabinet_refs ON cabinet_refs.ref_id = refs.id
                    WHERE cabinet_refs.cabinet_id IN ({placeholders})
                    ORDER BY refs.id
                """, tuple(cabinet_ids))
            return [Reference(row["id"], row["taxon"], row["title"], json.loads(row["sketch"]))
                    for row in rows]

    def reference_index(self):
        with self.connection() as db:
            return [dict(row) for row in
                    db.execute("SELECT id, taxon, title FROM refs ORDER BY id")]

    def reference_exists(self, ref_id):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM refs WHERE id = ?", (ref_id,)).fetchone() is not None

    def cabinets(self):
        with self.connection() as db:
            cards = []
            for row in db.execute("SELECT * FROM cabinets ORDER BY created_at, id"):
                members = [dict(member) for member in db.execute("""
                    SELECT refs.id, refs.taxon, refs.title FROM refs
                    JOIN cabinet_refs ON cabinet_refs.ref_id = refs.id
                    WHERE cabinet_refs.cabinet_id = ? ORDER BY refs.id
                """, (row["id"],))]
                cards.append({"id": row["id"], "title": row["title"],
                              "created_at": row["created_at"], "refs": members})
            return cards

    def cabinet_titles(self, cabinet_ids):
        if not cabinet_ids:
            return {}
        placeholders = ",".join("?" * len(cabinet_ids))
        with self.connection() as db:
            return {row["id"]: row["title"] for row in db.execute(
                f"SELECT id, title FROM cabinets WHERE id IN ({placeholders})", tuple(cabinet_ids))}

    def add_cabinet(self, cabinet_id, title):
        with self.connection() as db:
            db.execute("INSERT INTO cabinets (id, title, created_at) VALUES (?, ?, ?)",
                       (cabinet_id, title, now()))

    def rename_cabinet(self, cabinet_id, title):
        with self.connection() as db:
            return db.execute("UPDATE cabinets SET title = ? WHERE id = ?",
                              (title, cabinet_id)).rowcount == 1

    def remove_cabinet(self, cabinet_id):
        """Drop the cabinet and its roster; references and past verdicts stay."""
        with self.connection() as db:
            db.execute("DELETE FROM cabinet_refs WHERE cabinet_id = ?", (cabinet_id,))
            return db.execute("DELETE FROM cabinets WHERE id = ?", (cabinet_id,)).rowcount == 1

    def set_membership(self, cabinet_id, ref_id, joined):
        with self.connection() as db:
            if joined:
                db.execute("INSERT OR IGNORE INTO cabinet_refs (cabinet_id, ref_id) VALUES (?, ?)",
                           (cabinet_id, ref_id))
            else:
                db.execute("DELETE FROM cabinet_refs WHERE cabinet_id = ? AND ref_id = ?",
                           (cabinet_id, ref_id))

    def add_reference(self, ref, case_id):
        with self.connection() as db:
            changed = db.execute("INSERT INTO refs VALUES (?, ?, ?, ?, ?) ON CONFLICT(case_id) DO NOTHING",
                                 (ref.id, ref.taxon, ref.title, encode(ref.sketch), case_id)).rowcount
            if not changed:
                return dict(db.execute(
                    "SELECT id,taxon,title FROM refs WHERE case_id = ?", (case_id,)
                ).fetchone()), False
            return {"id": ref.id, "taxon": ref.taxon, "title": ref.title}, True

    def cases(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT cases.id, title, cases.created_at, COUNT(verdicts.id) AS runs
                FROM cases LEFT JOIN verdicts ON cases.id = verdicts.case_id
                GROUP BY cases.id ORDER BY cases.created_at DESC, cases.id LIMIT 40
            """)]

    def get_case(self, case_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
            if row is None:
                return None
            verdicts = db.execute("""
                SELECT * FROM verdicts WHERE case_id = ? ORDER BY created_at DESC, id
            """, (case_id,))
            enrolled = db.execute("SELECT id,taxon,title FROM refs WHERE case_id = ?", (case_id,)).fetchone()
            return {
                **dict(row), "sketch": json.loads(row["sketch"]),
                "enrolled": dict(enrolled) if enrolled else None,
                "verdicts": [
                    {"id": v["id"], "created_at": v["created_at"], "result": json.loads(v["result"]),
                     "reference_ids": json.loads(v["reference_ids"]),
                     "scope": json.loads(v["scope"]) if v["scope"] else dict(ALL_LIBRARY_SCOPE)}
                    for v in verdicts
                ],
            }

    def save_verdict(self, case, verdict_id, result, reference_ids, scope, *, new=False):
        with self.connection() as db:
            if new:
                db.execute("INSERT INTO cases VALUES (?, ?, ?, ?)",
                           (case["id"], case["title"], encode(case["sketch"]), now()))
            db.execute("INSERT INTO verdicts (id, case_id, created_at, result, reference_ids, scope)"
                       " VALUES (?, ?, ?, ?, ?, ?)",
                       (verdict_id, case["id"], now(), encode(result),
                        encode(reference_ids), encode(scope)))
