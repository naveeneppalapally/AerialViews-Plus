"""Admission for ONE project, shared by every process and operation."""
from dataclasses import dataclass
from contextlib import contextmanager
import json
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo


class QuotaBlocked(Exception):
    def __init__(self, message, reason='UNVERIFIED_OR_BUSY'):
        super().__init__(message)
        self.reason = reason


@contextmanager
def project_lease(state, project, owner, seconds=300, now=None):
    now = time.time() if now is None else now
    with state.transaction() as db:
        row = db.execute('SELECT * FROM project_locks WHERE project=?', (project,)).fetchone()
        if row and row['expires'] > now:
            raise QuotaBlocked('One in-flight audit per project; another process holds admission')
        db.execute('INSERT OR REPLACE INTO project_locks VALUES (?,?,?)', (project, owner, now + seconds))
    try:
        yield
    finally:
        state.db.execute('DELETE FROM project_locks WHERE project=? AND owner=?', (project, owner))


@dataclass(frozen=True)
class Limits:
    project: str
    rpm: int
    tpm: int
    rpd: int
    daily_video_seconds: int
    context_tokens: int
    verified_at: float
    billing_disabled: bool
    daily_reset_offset_seconds: int = 0
    headroom: float = 0.75
    daily_reset_timezone: str | None = None

    def validate(self, now):
        if not self.project or self.billing_disabled is not True or not 0 < self.headroom <= 0.75:
            raise QuotaBlocked('One confirmed free project with billing disabled required')
        if any(type(x) is not int or x <= 0 for x in (self.rpm, self.tpm, self.rpd,
                                                     self.daily_video_seconds, self.context_tokens)):
            raise QuotaBlocked('Actual project/model limits required; no guessed defaults')
        if not 0 <= now - self.verified_at <= 86400:
            raise QuotaBlocked('Reverify official documentation and project quotas before live requests')
        if type(self.daily_reset_offset_seconds) is not int or not -86400 <= self.daily_reset_offset_seconds <= 86400:
            raise QuotaBlocked('Confirmed provider daily-reset coordinate required')
        if self.daily_reset_timezone is not None:
            try:
                ZoneInfo(self.daily_reset_timezone)
            except (ValueError, KeyError, TypeError):
                raise QuotaBlocked('Valid provider reset timezone required') from None


def admit(state, limits, tokens, video_seconds, operation, now=None):
    now = time.time() if now is None else now
    limits.validate(now)
    if type(tokens) is not int or tokens <= 0 or video_seconds < 0:
        raise ValueError('Exact measured tokens or explicit conservative reservation required')
    if tokens > limits.context_tokens or tokens > int(limits.tpm * limits.headroom):
        raise QuotaBlocked('Subdivide and remeasure exact configured request', 'REQUEST_SIZE')
    day_start = ((now - limits.daily_reset_offset_seconds) // 86400) * 86400 + limits.daily_reset_offset_seconds
    if limits.daily_reset_timezone:
        day_start = datetime.fromtimestamp(now, ZoneInfo(limits.daily_reset_timezone)).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
    with state.transaction() as db:
        projects = {r[0] for r in db.execute('SELECT DISTINCT project FROM reservations')}
        if projects - {limits.project}:
            raise QuotaBlocked('Project rotation is disabled')
        minute = db.execute('SELECT COUNT(*),COALESCE(SUM(tokens),0) FROM reservations WHERE project=? AND at>?',
                            (limits.project, now - 60)).fetchone()
        daily = db.execute('SELECT COUNT(*),COALESCE(SUM(video_seconds),0) FROM reservations WHERE project=? AND at>=?',
                           (limits.project, day_start)).fetchone()
        if (daily[0] >= max(1,int(limits.rpd*limits.headroom)) or
                daily[1] + video_seconds > limits.daily_video_seconds*limits.headroom):
            raise QuotaBlocked('Daily project allowance exhausted; checkpoint and resume after reset', 'DAILY_ALLOWANCE')
        if (minute[0] >= max(1, int(limits.rpm * limits.headroom)) or
                minute[1] + tokens > int(limits.tpm * limits.headroom)):
            raise QuotaBlocked('Project minute allowance exhausted; no GPU waiting', 'MINUTE_WINDOW')
        reservation = str(uuid.uuid4())
        db.execute('INSERT INTO reservations VALUES (?,?,?,?,?,?,NULL)',
                   (reservation, limits.project, now, tokens, video_seconds, operation))
        return reservation


def record_usage(state, reservation, usage):
    # Never release failed/ambiguous calls or video reservations automatically.
    total = usage.get('total_tokens')
    if type(total) is int and total >= 0:
        state.db.execute('UPDATE reservations SET actual_usage=?,tokens=MAX(tokens,?) WHERE id=?',
                         (json.dumps(usage), total, reservation))
    else:
        # Retain malformed/missing metadata for inspection without releasing admission.
        state.db.execute('UPDATE reservations SET actual_usage=? WHERE id=?', (json.dumps(usage), reservation))
