"""Optional Actions-monitor providers. No provider is enabled by importing this module."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
import hashlib
import re
import smtplib
import ssl
import urllib.error
import urllib.request

from scripts.automation_health_checkpoint import https_opener
from scripts.automation_health_evidence import utc_time

DAILY_CRON = "30 3 * * *"
SENT, FAILED, UNKNOWN = "sent", "failed", "unknown"
PING_URL = re.compile(r"https://hc-ping\.com/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SMTP_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{1,252}")


@dataclass(frozen=True)
class HeartbeatPolicy:
    interval_minutes: int = 1440
    grace_minutes: int = 480

    def __post_init__(self):
        if self.interval_minutes != 1440 or self.grace_minutes != 480:
            raise ValueError("Monitor heartbeat requires the daily schedule and its fixed eight-hour grace period")

    @staticmethod
    def _daily_slot(now):
        return now.astimezone(timezone.utc).replace(hour=3, minute=30, second=0, microsecond=0)

    def slot(self, now):
        """The 03:30 UTC slot, eligible until (not including) its deadline."""
        slot = self._daily_slot(now)
        return slot if slot <= now < slot + timedelta(minutes=self.grace_minutes) else None

    def overdue(self, last_ping, now):
        """Offline model for the configured Cron check, not a rolling interval or live alert."""
        if last_ping is None:
            return False  # Healthchecks is "New" until a first success arms it.
        last = utc_time(last_ping)
        expected = self._daily_slot(last)
        if expected <= last:
            expected += timedelta(days=1)
        return now >= expected + timedelta(minutes=self.grace_minutes)


def smtp_address(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 254 or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise ValueError("Invalid automation email address")
    parsed = Address(addr_spec=value)
    if not parsed.username or not parsed.domain or parsed.addr_spec != value:
        raise ValueError("Configure exactly one address for sender and recipient")
    return parsed


class SMTPProvider:
    """One verified STARTTLS submission; errors after DATA may be ambiguous."""

    def __init__(self, host, port, sender, recipient, username, password, *, factory=None):
        if (not SMTP_HOST.fullmatch(host) or port != 587 or not username or not password
                or any(len(s) > 512 or "\r" in s or "\n" in s for s in (username, password))):
            raise ValueError("Invalid automation SMTP configuration")
        self.host, self.port = host, port
        self.sender, self.recipient = smtp_address(sender), smtp_address(recipient)
        self.username, self.password = username, password
        self.factory = factory or smtplib.SMTP

    def __call__(self, alert):
        msg = EmailMessage()
        msg["Subject"] = f"AerialViews+ — {alert.title}"
        msg["From"], msg["To"] = self.sender, self.recipient
        identifier = hashlib.sha256(alert.dedup_key.encode()).hexdigest()
        msg["Message-ID"] = f"<avp-health-{identifier}@{self.sender.domain}>"
        msg.set_content(alert.summary)
        client = None
        submitting = False
        try:
            client = self.factory(self.host, self.port, timeout=8)
            client.starttls(context=ssl.create_default_context())
            client.login(self.username, self.password)
            submitting = True
            # Only one recipient is allowed. No recipient, error text or server response is recorded.
            refused = client.send_message(msg)
            return FAILED if refused else SENT
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            return FAILED if not submitting or isinstance(exc, smtplib.SMTPRecipientsRefused) or (
                400 <= exc.smtp_code <= 599) else UNKNOWN
        except (OSError, ValueError):
            return UNKNOWN if submitting else FAILED
        finally:
            if client is not None:
                try:
                    client.close()
                except OSError:
                    pass  # Do not change the accepted DATA result because of a failed QUIT/close.


class HealthchecksProvider:
    """Separate checker heartbeat, never the Vivo/YouTube ping endpoint."""

    def __init__(self, url, *, opener=None):
        if not PING_URL.fullmatch(url):
            raise ValueError("Configure an HTTPS Healthchecks.io UUID ping URL")
        self.url = url
        self.open = opener or https_opener()

    def __call__(self):
        try:
            req = urllib.request.Request(self.url, method="POST", data=b"", headers={"User-Agent": "AVP-Health"})
            with self.open(req, timeout=8) as response:
                # Healthchecks also returns HTTP 200 when a UUID is unknown or rate-limited.
                # Only a bounded, explicit acknowledgement is success.
                return response.status == 200 and response.read(32) in (b"OK", b"OK\n", b"OK\r\n")
        except urllib.error.HTTPError as error:
            error.close()
            return False
        except (OSError, ValueError):
            return False
