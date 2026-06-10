from __future__ import annotations

import logging
import platform
import subprocess
from dataclasses import dataclass
from typing import Protocol


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notification:
    title: str
    message: str


class NotificationProvider(Protocol):
    def send(self, notification: Notification) -> bool:
        ...


class DesktopNotificationProvider:
    def send(self, notification: Notification) -> bool:
        if platform.system() == "Windows":
            return self._send_windows_popup(notification)
        logger.info("Desktop notification: %s - %s", notification.title, notification.message)
        return False

    def _send_windows_popup(self, notification: Notification) -> bool:
        title = _ps_quote(notification.title)
        message = _ps_quote(notification.message)
        command = (
            "$shell = New-Object -ComObject WScript.Shell; "
            f"$shell.Popup({message}, 8, {title}, 64) | Out-Null"
        )
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", command],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("Desktop notification failed: %s", exc)
            return False
        return True


class NullNotificationProvider:
    def send(self, notification: Notification) -> bool:
        logger.info("Notification suppressed: %s - %s", notification.title, notification.message)
        return True


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
