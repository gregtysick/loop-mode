"""Candidate helpers for preparing a Loop Mode objective before approval."""
import launch_monitor


def prepare_objective(text):
    """Include opt-in identity before presenting the exact objective for approval."""
    if not text or not text.strip():
        raise ValueError('objective required')
    return text if '[loop mode]' in text.lower() else '[Loop Mode] ' + text


def launch_observer():
    """Best-effort candidate hook; caller must proceed even if this returns False."""
    return launch_monitor.launch()


def activate_approved(prepared, approved, activate, launch=launch_observer):
    """Stage integration: validate exact approved text, then best-effort launch and activate.

    The caller supplies its supported same-thread native activation callback. No existing
    goal is modified, and launch failure never suppresses legitimate activation.
    """
    if not prepared or prepared != approved or '[loop mode]' not in prepared.lower():
        raise ValueError('exact marked objective approval required')
    try:
        monitor_requested = bool(launch())
    except Exception:
        monitor_requested = False
    return activate(prepared), monitor_requested
