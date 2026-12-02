"""Amazon SES email backend (boto3) — uses the same IAM role / keys as S3."""

from __future__ import annotations

import logging
from email.utils import parseaddr

import boto3
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


def _ses_source(from_email: str) -> str:
    """SES Source must be a bare address; display names stay in the MIME From header."""
    _, addr = parseaddr(from_email or "")
    return (addr or from_email or "").strip()


class SesEmailBackend(BaseEmailBackend):
    """Send Django email via Amazon SES API (SendEmail / SendRawEmail)."""

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently, **kwargs)
        region = getattr(settings, "AWS_SES_REGION_NAME", None) or getattr(
            settings, "AWS_S3_REGION_NAME", None
        ) or "ap-southeast-1"
        self.client = boto3.client("ses", region_name=region)

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        sent = 0
        for message in email_messages:
            try:
                self._send(message)
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
                logger.exception("SES send failed for %s", message.to)
        return sent

    def _send(self, message):
        from_email = message.from_email or settings.DEFAULT_FROM_EMAIL
        source = _ses_source(from_email)
        destinations = list(message.to) + list(message.cc) + list(message.bcc)

        # Prefer raw MIME when there are attachments / alternatives (HTML + text).
        if message.attachments or getattr(message, "alternatives", None):
            raw = message.message()
            self.client.send_raw_email(
                Source=source,
                Destinations=destinations,
                RawMessage={"Data": raw.as_bytes()},
            )
            return

        body: dict = {"Text": {"Data": message.body, "Charset": "UTF-8"}}
        self.client.send_email(
            Source=source,
            Destination={"ToAddresses": list(message.to), "CcAddresses": list(message.cc)},
            Message={
                "Subject": {"Data": message.subject, "Charset": "UTF-8"},
                "Body": body,
            },
        )
