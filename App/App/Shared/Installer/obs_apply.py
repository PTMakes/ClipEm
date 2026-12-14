"""Saving OBS settings and restarting OBS to apply them - for Settings
(tray-widget/settings_dialog.py) and the clip editor's "Make this the clips
folder" (tray-widget/clip_browser.py). OBS reads its config only when it
starts, so while it's running a change is queued
(obs_config.queue_obs_settings) and applied by a restart, or the next time
ClipEm starts OBS."""

import logging

import obs_config
import obs_process
from clipem_common import OBS_RESTART_FLAG, start_clipem

log = logging.getLogger(__name__)


def save_obs_settings(obs_settings, initial_obs_settings):
    """Saves whichever OBS settings differ from initial_obs_settings. They're
    queued first either way, so nothing is lost if applying fails halfway;
    then applied straight away unless OBS is running. Returns "unchanged",
    "applied", or "queued" (OBS is running - offer a restart)."""
    changed = {k: v for k, v in obs_settings.items() if v != initial_obs_settings.get(k)}
    if not changed:
        return "unchanged"
    obs_config.queue_obs_settings(changed)
    if obs_process.obs_running():
        return "queued"
    obs_config.apply_pending_obs_settings()
    return "applied"


def restart_obs_with_queued_settings(log=log, start=lambda args: start_clipem(args)):
    """Closes OBS (stopping its outputs first, so it doesn't stop to ask
    "are you sure?"), applies the queued settings and starts it again via
    run.py. Returns None on success, or an error message."""
    # Queued settings aren't applied yet, so the websocket settings on disk
    # are still the running OBS's - close_obs_stopping_outputs connects with those.
    if not obs_process.close_obs_stopping_outputs(log):
        return (
            "OBS didn't close (it may be showing a dialog). Your settings are saved "
            "and will apply the next time ClipEm starts OBS."
        )
    applied = obs_config.apply_pending_obs_settings()
    log.info(f"Restart OBS: applied {sorted(applied)}")
    # The tray widget keeps running: tell run.py that's expected, or it asks
    # whether to start "a second copy of ClipEm".
    start([OBS_RESTART_FLAG])
    return None
