from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from app.gui import motion

_FADE = "_utabako_fade"
_SLIDE = "_utabako_slide"


def cancel_fade(widget: QWidget) -> None:
    anim = getattr(widget, _FADE, None)
    if anim is not None:
        setattr(widget, _FADE, None)
        anim.stop()
        widget.setGraphicsEffect(None)


def fade_in(widget: QWidget, duration: int = motion.PAGE_FADE_MS) -> QPropertyAnimation:
    cancel_fade(widget)
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda w=widget, a=anim: _fade_done(w, a))
    setattr(widget, _FADE, anim)
    anim.start()
    return anim


def _fade_done(widget: QWidget, anim: QPropertyAnimation) -> None:
    if getattr(widget, _FADE, None) is anim:
        setattr(widget, _FADE, None)
        widget.setGraphicsEffect(None)


def is_fading(widget: QWidget) -> bool:
    return getattr(widget, _FADE, None) is not None


def stop_slide(widget: QWidget) -> None:
    anim = getattr(widget, _SLIDE, None)
    if anim is not None:
        setattr(widget, _SLIDE, None)
        anim.stop()


def slide_to(widget: QWidget, rect: QRect, duration: int = motion.NAV_SLIDE_MS) -> QPropertyAnimation:
    stop_slide(widget)
    anim = QPropertyAnimation(widget, b"geometry", widget)
    anim.setDuration(duration)
    anim.setStartValue(widget.geometry())
    anim.setEndValue(rect)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda w=widget, a=anim: setattr(w, _SLIDE, None) if getattr(w, _SLIDE, None) is a else None)
    setattr(widget, _SLIDE, anim)
    anim.start()
    return anim


def is_sliding(widget: QWidget) -> bool:
    return getattr(widget, _SLIDE, None) is not None
