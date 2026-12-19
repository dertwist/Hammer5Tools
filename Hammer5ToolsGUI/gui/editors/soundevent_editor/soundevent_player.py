"""Soundevent playback utility for CS2 via the console channel.

This module provides a simple, fire-and-forget function to trigger
CS2 sound events on a CS2 instance that Hammer5Tools launched (only that
one opens the console command pipe).

Constraints:
- Fire-and-forget: no completion/finish detection.
- Tell the user and return False when CS2 is not reachable.
- Do not spawn a CS2 process. Only talk to an existing one.
"""
from __future__ import annotations

from gui.other.cs2_netcon import CS2Netcon
from gui.widgets import require_cs2


def _send_netcon_command(cmd: str) -> bool:
    """Send a single command line to CS2 netconsole. Kept for backwards compatibility."""
    return CS2Netcon.send(cmd)


def play_soundevent(event_name: str) -> bool:
    """Trigger a CS2 sound event by name using netconsole.

    Sends two commands in order:
    1) snd_sos_stop_all_soundevents
    2) snd_sos_start_soundevent <event_name>

    Returns:
        True if both commands were sent successfully, False otherwise.
    """
    if not event_name or not isinstance(event_name, str):
        return False
    clean_name = event_name.strip().replace("\r", "").replace("\n", "")
    if not clean_name:
        return False
    if not require_cs2("play a soundevent"):
        return False
    ok1 = CS2Netcon.send("snd_sos_stop_all_soundevents")
    ok2 = CS2Netcon.send(f"snd_sos_start_soundevent {clean_name}")
    return ok1 and ok2


def stop_soundevents() -> bool:
    """Stop every sound event playing in CS2."""
    return require_cs2("stop sound events") and CS2Netcon.send("snd_sos_stop_all_soundevents")

