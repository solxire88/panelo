"""Alert delivery: a Slack incoming webhook and/or SMTP, both optional and set by the environment.

    ALERT_SLACK_WEBHOOK_PATH   file holding the webhook URL (a secret)
    ALERT_SMTP_HOST, ALERT_SMTP_PORT (587), ALERT_SMTP_USER, ALERT_SMTP_PASSWORD_PATH
    ALERT_EMAIL_FROM, ALERT_EMAIL_TO (comma separated)

The two secrets are given as _PATH, not _FILE: with-secrets.sh exports every *_FILE and fails if it is absent.
With none set, alerts are still recorded in meta.alert_event and shown in the health app; they are logged.
"""

import json
import logging
import os
import smtplib
import urllib.request
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("alerts")


def _secret(path: str | None) -> str | None:
    if not path or not Path(path).is_file():
        return None
    return Path(path).read_text(encoding="utf-8").strip() or None


def _slack(url: str) -> Callable[[str], None]:
    def send(message: str) -> None:
        if not url.startswith("https://"):
            raise OSError("the Slack webhook must be an https URL")
        request = urllib.request.Request(  # noqa: S310 (checked to be https)
            url,
            data=json.dumps({"text": message}).encode(),
            headers={"content-type": "application/json"},
        )
        urllib.request.urlopen(request, timeout=15).close()  # noqa: S310

    return send


def _email(env: Mapping[str, str]) -> Callable[[str], None]:
    def send(message: str) -> None:
        mail = EmailMessage()
        mail["Subject"] = f"Survey pipeline: {message[:80]}"
        mail["From"] = env["ALERT_EMAIL_FROM"]
        mail["To"] = env["ALERT_EMAIL_TO"]
        mail.set_content(message)
        with smtplib.SMTP(
            env["ALERT_SMTP_HOST"], int(env.get("ALERT_SMTP_PORT", "587")), timeout=15
        ) as smtp:
            smtp.starttls()
            password = _secret(env.get("ALERT_SMTP_PASSWORD_PATH"))
            if env.get("ALERT_SMTP_USER") and password:
                smtp.login(env["ALERT_SMTP_USER"], password)
            smtp.send_message(mail)

    return send


def sender_from_env(env: Mapping[str, str] | None = None) -> Callable[[str], None]:
    env = os.environ if env is None else env
    channels: list[Callable[[str], None]] = []
    url = _secret(env.get("ALERT_SLACK_WEBHOOK_PATH"))
    if url:
        channels.append(_slack(url))
    if env.get("ALERT_SMTP_HOST") and env.get("ALERT_EMAIL_TO") and env.get("ALERT_EMAIL_FROM"):
        channels.append(_email(env))

    def send(message: str) -> None:
        log.warning("%s", message)
        for channel in channels:
            channel(message)

    return send
