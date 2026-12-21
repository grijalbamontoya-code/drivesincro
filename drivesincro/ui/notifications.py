"""Notificaciones nativas de escritorio mediante libnotify (con fallback seguro)."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_NOTIFY_READY = False
try:
    import gi

    gi.require_version("Notify", "0.7")
    from gi.repository import Notify

    if Notify.init("DriveSincro"):
        _NOTIFY_READY = True
except Exception as exc:
    logger.debug("libnotify no disponible: %s", exc)
    Notify = None  # type: ignore[assignment]


def send_notification(title: str, body: str, urgency: str = "normal") -> None:
    """Muestra una notificación de escritorio en Linux Mint."""
    if not _NOTIFY_READY or Notify is None:
        return
    try:
        notif = Notify.Notification.new(title, body, "drivesincro")
        if urgency == "critical":
            notif.set_urgency(Notify.Urgency.CRITICAL)
        elif urgency == "low":
            notif.set_urgency(Notify.Urgency.LOW)
        else:
            notif.set_urgency(Notify.Urgency.NORMAL)
        notif.show()
    except Exception as exc:
        logger.debug("Error mostrando notificación: %s", exc)
