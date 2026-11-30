"""SQLite leases, exact evidence, persistent discovery rewards and remote receipts."""
from contextlib import contextmanager
from dataclasses import asdict
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid
from .contracts import Candidate, Source, canonical, digest


class State:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS candidates(id TEXT PRIMARY KEY, source_id TEXT NOT NULL
                REFERENCES sources(id), body TEXT NOT NULL, inspection TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, stage TEXT NOT NULL,
                body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING', attempts INTEGER NOT NULL DEFAULT 0,
                owner TEXT, expires REAL, error TEXT, result TEXT);
            CREATE TABLE IF NOT EXISTS attempts(id TEXT NOT NULL, attempt INTEGER NOT NULL,
                started REAL NOT NULL, finished REAL, state TEXT NOT NULL, detail TEXT,
                PRIMARY KEY(id,attempt));
            CREATE TABLE IF NOT EXISTS job_deferrals(id TEXT PRIMARY KEY REFERENCES jobs(id),
                not_before REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS audits(key TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, project TEXT NOT NULL,
                at REAL NOT NULL, tokens INTEGER NOT NULL, video_seconds REAL NOT NULL,
                operation TEXT NOT NULL, actual_usage TEXT);
            CREATE TABLE IF NOT EXISTS outcomes(arm TEXT PRIMARY KEY, exceptional_ms INTEGER NOT NULL,
                cost_seconds REAL NOT NULL, empty_rounds INTEGER NOT NULL, cooldown_until REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS rewards(arm TEXT NOT NULL, footage TEXT NOT NULL,
                start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS token_counts(key TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS project_locks(project TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS qualifications(id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS receipts(hash TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS shot_fingerprints(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, revision TEXT NOT NULL, body TEXT NOT NULL);
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def source(self, source):
        # Identity reused, revision changes invalidate all old candidates at publication.
        self.db.execute("INSERT INTO sources VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                        (source.source_id, canonical(asdict(source)).decode()))

    def candidate(self, candidate, inspection=None):
        row = self.db.execute("SELECT body FROM sources WHERE id=?", (candidate.source_id,)).fetchone()
        if not row:
            raise ValueError("Unknown source")
        source = Source(**json.loads(row[0]))
        if source.revision != candidate.source_revision or candidate.bounds.end_ms > source.duration_ms:
            raise ValueError("Stale source or out-of-range candidate")
        self.db.execute("INSERT INTO candidates VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body,inspection=excluded.inspection",
                        (candidate.candidate_id, candidate.source_id, canonical(candidate.to_dict()).decode(),
                         canonical(inspection).decode() if inspection else None))

    def enqueue(self, stage, body, job_id=None):
        job_id = job_id or digest({"stage": stage, "body": body})
        self.db.execute("INSERT OR IGNORE INTO jobs(id,stage,body) VALUES (?,?,?)",
                        (job_id, stage, canonical(body).decode()))
        return job_id

    def claim(self, stage, owner, lease_seconds=900, now=None):
        now = time.time() if now is None else now
        with self.transaction() as db:
            expired = db.execute("SELECT * FROM jobs WHERE state='RUNNING' AND expires<=?", (now,)).fetchall()
            for row in expired:
                db.execute("UPDATE attempts SET finished=?,state='AMBIGUOUS_INTERRUPTION',detail=? WHERE id=? AND attempt=?",
                           (now, 'Remote request may have completed; budget reservation retained', row['id'], row['attempts']))
                db.execute("UPDATE jobs SET state=?,owner=NULL,expires=NULL,error='Interrupted lease' WHERE id=?",
                           ('RETRYABLE' if row['attempts'] < 3 else 'ATTEMPTS_EXHAUSTED', row['id']))
            row = db.execute("SELECT * FROM jobs WHERE stage=? AND state IN ('PENDING','RETRYABLE') AND attempts<3 "
                             "AND NOT EXISTS (SELECT 1 FROM job_deferrals d WHERE d.id=jobs.id AND d.not_before>?) "
                             "ORDER BY rowid LIMIT 1", (stage, now)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE jobs SET state='RUNNING',attempts=attempts+1,owner=?,expires=? WHERE id=?",
                       (owner, now + lease_seconds, row['id']))
            db.execute("INSERT INTO attempts VALUES (?,?,?,NULL,'RUNNING',NULL)",
                       (row['id'], row['attempts'] + 1, now))
            db.execute('DELETE FROM job_deferrals WHERE id=?', (row['id'],))
            return {**dict(row), 'attempts': row['attempts'] + 1, 'body': json.loads(row['body'])}

    def next_ready_delay(self, stage, now=None):
        now = time.time() if now is None else now
        row = self.db.execute("SELECT MIN(d.not_before) FROM jobs j JOIN job_deferrals d ON d.id=j.id "
                              "WHERE j.stage=? AND j.state='RETRYABLE' AND j.attempts<3", (stage,)).fetchone()
        return None if row[0] is None else max(0, row[0] - now)

    def finish(self, job, owner, result=None, state='DONE', detail='', now=None, retry_at=None):
        if state not in {'DONE', 'RETRYABLE', 'INACCESSIBLE', 'UNCERTAIN', 'QUOTA_BLOCKED', 'FAILED'}:
            raise ValueError("Unknown operational state")
        now = time.time() if now is None else now
        if retry_at is not None and (state != 'RETRYABLE' or type(retry_at) not in (int, float)
                                     or not math.isfinite(retry_at) or retry_at < now):
            raise ValueError('Finite future retry time requires a retryable attempt')
        with self.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job['id'],)).fetchone()
            if row['state'] != 'RUNNING' or row['owner'] != owner or row['expires'] <= now:
                raise ValueError("Lost lease; stale result cannot commit")
            if state == 'RETRYABLE' and row['attempts'] >= 3:
                state = 'ATTEMPTS_EXHAUSTED'
            db.execute("UPDATE jobs SET state=?,result=?,error=?,owner=NULL,expires=NULL WHERE id=?",
                       (state, canonical(result).decode() if result is not None else None, detail, job['id']))
            db.execute("UPDATE attempts SET finished=?,state=?,detail=? WHERE id=? AND attempt=?",
                       (now, state, detail, job['id'], row['attempts']))
            db.execute('DELETE FROM job_deferrals WHERE id=?', (job['id'],))
            if retry_at is not None and state == 'RETRYABLE':
                db.execute('INSERT INTO job_deferrals VALUES (?,?)', (job['id'], retry_at))

    def heartbeat(self, job_id, owner, lease_seconds=900):
        now = time.time()
        changed = self.db.execute("UPDATE jobs SET expires=? WHERE id=? AND owner=? AND state='RUNNING' AND expires>?",
                                  (now + lease_seconds, job_id, owner, now)).rowcount
        if not changed:
            raise ValueError("Lost lease")

    def resume(self, job_id, reason):
        if not reason.strip():
            raise ValueError('Explicit access/quota/review resolution required')
        with self.transaction() as db:
            changed = db.execute("UPDATE jobs SET state='PENDING',error=? WHERE id=? AND state IN ('QUOTA_BLOCKED','INACCESSIBLE','UNCERTAIN','FAILED') AND attempts<3",
                                 ('Manually resumed: ' + reason, job_id)).rowcount
            if not changed:
                raise ValueError('Job is active, complete, absent or attempts exhausted')

    def audit(self, request, report, completion):
        from .audit import validate
        validate(request, report, completion)
        value = {'request': asdict(request), 'report': report, 'completion': completion}
        existing = self.db.execute('SELECT body FROM audits WHERE key=?', (request.key,)).fetchone()
        if existing and existing[0] != canonical(value).decode():
            raise ValueError('Immutable evidence cannot be overwritten')
        self.db.execute('INSERT OR IGNORE INTO audits VALUES (?,?)', (request.key, canonical(value).decode()))

    def cached(self, request):
        row = self.db.execute('SELECT body FROM audits WHERE key=?', (request.key,)).fetchone()
        return json.loads(row[0]) if row else None

    def reward(self, arm, verified_segments, cost_seconds, now=None):
        from .contracts import Interval, union_ms
        now = time.time() if now is None else now
        import math
        if type(cost_seconds) not in (int, float) or not math.isfinite(cost_seconds) or cost_seconds <= 0:
            raise ValueError('Measured positive resource cost required')
        gained = 0
        with self.transaction() as db:
            for candidate in verified_segments:
                if candidate.fixture:
                    raise ValueError('Synthetic examples cannot train discovery')
                qualification = db.execute('SELECT body FROM qualifications WHERE id=?', (candidate.candidate_id,)).fetchone()
                if not qualification:
                    raise ValueError('Discovery rewards require validated incremental exceptional minutes')
                evidence = json.loads(qualification[0])
                source = db.execute('SELECT body FROM sources WHERE id=?', (candidate.source_id,)).fetchone()
                if not source or json.loads(source[0])['revision'] != candidate.source_revision or evidence['source_revision'] != candidate.source_revision:
                    raise ValueError('Stale discovery reward evidence')
                if (evidence['source_id'] != candidate.source_id or evidence['start_ms'] != candidate.bounds.start_ms or
                    evidence['end_ms'] != candidate.bounds.end_ms or evidence['footage_id'] != candidate.footage_id or
                    evidence['footage_start_ms'] != candidate.footage_bounds.start_ms or evidence['footage_end_ms'] != candidate.footage_bounds.end_ms):
                    raise ValueError('Discovery reward disagrees with qualified canonical interval')
                # Global overlap removal across arms, URLs and themes.
                old = [Interval(r[0], r[1]) for r in db.execute('SELECT start_ms,end_ms FROM rewards WHERE footage=?',
                                                               (candidate.footage_id,))]
                gained += union_ms(old + [candidate.footage_bounds]) - union_ms(old)
                db.execute('INSERT INTO rewards VALUES (?,?,?,?)', (arm, candidate.footage_id,
                                                                    candidate.footage_bounds.start_ms, candidate.footage_bounds.end_ms))
            old = db.execute('SELECT * FROM outcomes WHERE arm=?', (arm,)).fetchone()
            empty = 0 if gained else (old['empty_rounds'] if old else 0) + 1
            cooldown = now + min(7 * 86400, 3600 * 2 ** min(empty, 8)) if empty >= 3 else 0
            db.execute('INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?,?)',
                       (arm, gained + (old['exceptional_ms'] if old else 0),
                        cost_seconds + (old['cost_seconds'] if old else 0), empty, cooldown))
        return gained

    def snapshot(self, path):
        target = sqlite3.connect(path)
        try:
            self.db.backup(target)
        finally:
            target.close()

    def receipt(self, receipt):
        if not all(receipt.get(x) for x in ('sha256', 'remote_id', 'version', 'verified_at', 'download_sha256')):
            raise ValueError('Missing remote confirmation')
        if receipt['sha256'] != receipt['download_sha256']:
            raise ValueError('Remote round-trip checksum mismatch')
        self.db.execute('INSERT OR REPLACE INTO receipts VALUES (?,?)', (receipt['sha256'], canonical(receipt).decode()))
