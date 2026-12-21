"""Missing-audio detection for the tray widget: catches the mic or the desktop
audio dropping out of clips, fixes what it can, and keeps telling the user
about what it can't.

OBS's global audio inputs (Settings > Audio - the ones Setup configures;
GetSpecialInputs' mic1-mic4 and desktop1-desktop2) are checked every
CHECK_INTERVAL_SECONDS while OBS is recording or running the replay buffer.

Mic:
- Not on track 1 (the mix every clip keeps): only notified - ClipEm never
  takes it off, so that's the user's doing.
- Volume below LOW_VOLUME_DB (as good as silent in the mix): put back where
  it was only if ClipEm's peak guard lowered it (it's in the guard's
  PEAK_GUARD_STATE_PATH, with the volume it had before - lowered over and
  over before the guard had a floor). Turned down by hand: only notified.
- No sound at all for DEAD_SECONDS: a live mic always has some noise, so the
  device has stopped delivering audio (unplugged, a Bluetooth headset
  switched profile, the default input changed under it). A noise gate makes
  a working mic just as silent between words, so with one on, the device
  itself is measured first (audio_levels.device_peak): sound there means
  the gate is only doing its job.
- Muted in OBS: only notified - muting may be on purpose.

Desktop audio: silent for DESKTOP_SILENT_SECONDS while an app is making
sound on the current output (audio_levels.heard_apps - measured, not just a
stream being open) means OBS has lost it - its device went away, or the
default output changed under it. Silence with nothing playing is just a
quiet PC. Muted in OBS: only notified.

Fixing (both): up to FIX_ATTEMPTS reopens of the device (re-applying its
settings), RETRY_SECONDS apart, each followed by a look at whether sound
came back. The device is never switched by ClipEm. Then the user is told -
and told again every ALERT_REPEAT_SECONDS, with another reopen each time,
for as long as it lasts - in an alert with a device picker
(detection_notice.py): the current device, a suggested one (for a mic, the
first other device found delivering sound, up to MAX_PROBED_DEVICES of them
measured, once per problem; else the default device) and a list of every
device OBS offers for it. Only a device the user picks there is switched to
(on the next tick, from the poll loop), and watching starts over. When sound
comes back after the user was told, they're told that too.

"No sound" comes from obs-websocket's InputVolumeMeters events (the Audio
Mixer's meters: level numbers only, several times a second - never audio),
so the tray's connection subscribes to them (EVENT_SUBSCRIPTIONS).
Notifications go through the tray's notify(). Everything is off while the
"Check for audio device problems" setting is (obs_config.load_mic_check_enabled).
"""

import json
import logging
import os
import threading
import time

from clipem_common import APP_DIR
from obsws_client import ObsWebSocketError

log = logging.getLogger("tray")

# obs-websocket's EventSubscription: All (the low-volume events, bits 0-10)
# plus InputVolumeMeters (1 << 16), which All leaves out.
EVENT_SUBSCRIPTIONS = 0x7FF | (1 << 16)

CHECK_INTERVAL_SECONDS = 10
DEAD_SECONDS = 60
DESKTOP_SILENT_SECONDS = 20
RETRY_SECONDS = 20
FIX_ATTEMPTS = 3
ALERT_REPEAT_SECONDS = 5 * 60
LOW_VOLUME_DB = -30.0
MAX_PROBED_DEVICES = 3  # each probe takes up to half a second on the poll loop (Linux)
# The peak guard's (Scripts/stuck_output_check.py): input uuid -> {"base":
# its volume (multiplier) before the guard lowered it, ...}.
PEAK_GUARD_STATE_PATH = os.path.join(APP_DIR, "cache", "peak_guard.json")
MIC_KEYS = ("mic1", "mic2", "mic3", "mic4")
DESKTOP_KEYS = ("desktop1", "desktop2")
MIX_TRACK = "1"
DEFAULT_DEVICE = "default"
NOISE_GATE_KIND = "noise_gate_filter"
DESKTOP = "desktop"  # the desktop inputs' trouble is tracked together


def _default_device_peak(device_id, flow):
    import audio_levels

    return audio_levels.device_peak(device_id, flow)


def _default_heard_apps(output_device):
    import audio_levels

    return audio_levels.heard_apps(output_device)


def peak_guard_base(input_uuid, path=PEAK_GUARD_STATE_PATH):
    """The volume (multiplier) the peak guard lowered this input from, or
    None if the guard hasn't lowered it (or it can't be told)."""
    if not input_uuid:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return None
    value = saved.get(input_uuid) if isinstance(saved, dict) else None
    base = value.get("base") if isinstance(value, dict) else value  # older saves: just the base
    if isinstance(base, (int, float)) and not isinstance(base, bool) and base > 0:
        return float(base)
    return None


class _Trouble:
    """An input that's gone silent, and what's been done about it."""

    def __init__(self, now):
        self.since = now  # sound after this means it's fixed
        self.attempts = 0
        self.next_fix = now
        self.told_at = None
        self.suggested = None  # the device suggested to switch to - worked out once
        self.suggested_done = False
        self.device_level = None  # what the device itself delivered, when measured
        self.apps = []  # desktop: the apps heard while it was silent


class MicCheck:
    """on_volume_meters(event) is the InputVolumeMeters handler (any thread);
    tick(client, enabled, writing) runs from the poll loop. `enabled` is a
    callable (the setting, re-read each tick); `writing`: OBS is recording or
    running the replay buffer. forget() on every (re)connect.

    device_peak(device_id, flow) and heard_apps(output_device) are
    audio_levels' - measured only once an input has gone silent.
    notify(message, picker=None): picker as detection_notices.notify's.
    guard_base(input_uuid): peak_guard_base."""

    def __init__(self, notify, clock=time.monotonic, interval_seconds=CHECK_INTERVAL_SECONDS,
                 dead_seconds=DEAD_SECONDS, device_peak=_default_device_peak, heard_apps=_default_heard_apps,
                 guard_base=peak_guard_base):
        self._notify = notify
        self._clock = clock
        self._interval = interval_seconds
        self._dead_seconds = dead_seconds
        self._device_peak = device_peak
        self._heard_apps = heard_apps
        self._guard_base = guard_base
        self._lock = threading.Lock()
        self._picks = []  # [(trouble key, input name, device id)] the user picked in an alert
        self._enabled = None
        self.forget()

    def forget(self):
        with self._lock:
            self._last_sound = {}  # input name -> clock time it last had any level above 0
        self._watch_since = {}  # input name -> clock time silence started being watched
        self._trouble = {}  # mic name or DESKTOP -> _Trouble
        self._told = {}  # (input name, problem) -> clock time the user was told
        self._next_check = None

    def on_volume_meters(self, event):
        now = self._clock()
        with self._lock:
            for meter in event.get("inputs") or []:
                levels = meter.get("inputLevelsMul") or []
                if any(value > 0 for channel in levels for value in channel):
                    self._last_sound[meter.get("inputName")] = now

    def tick(self, client, enabled, writing):
        self._switch_picked(client)  # the user's own choice: whatever the setting
        on = bool(enabled())
        if on != self._enabled:
            self._enabled = on
            log.info(f"Missing-audio detection: {'on' if on else 'off (Settings)'}.")
        if not on or not writing:
            # Nothing is being clipped - and silence while idle says nothing.
            self._watch_since.clear()
            return
        now = self._clock()
        if self._next_check is not None and now < self._next_check:
            return
        self._next_check = now + self._interval
        try:
            special = client.call("GetSpecialInputs")
            for name in [special[key] for key in MIC_KEYS if special.get(key)]:
                self._check_mic(client, name, now)
            desktops = [special[key] for key in DESKTOP_KEYS if special.get(key)]
            if desktops:
                self._check_desktop(client, desktops, now)
        except ObsWebSocketError as exc:
            log.warning(f"Missing-audio check failed: {exc}")
        except Exception:
            # A bug here must not look like a lost OBS connection to the poll loop.
            log.exception("Missing-audio check crashed")

    # -- what the meters say -------------------------------------------------

    def _silent_for(self, name, now):
        watch_since = self._watch_since.setdefault(name, now)
        with self._lock:
            last_sound = self._last_sound.get(name)
        return now - (max(watch_since, last_sound) if last_sound is not None else watch_since)

    def _sound_since(self, name, since):
        with self._lock:
            last_sound = self._last_sound.get(name)
        return last_sound is not None and last_sound > since

    # -- the mic ---------------------------------------------------------------

    def _check_mic(self, client, name, now):
        tracks = client.call("GetInputAudioTracks", {"inputName": name}).get("inputAudioTracks", {})
        if tracks and not tracks.get(MIX_TRACK, True):
            # ClipEm never takes it off track 1: someone did, maybe on purpose.
            self._tell_once(name, "track", f"Your mic ({name}) is off track 1 in OBS, so it isn't in your "
                                           "clips. Turn track 1 back on in its Advanced Audio Properties if "
                                           "that isn't on purpose.")
        else:
            self._told.pop((name, "track"), None)

        volume_db = client.call("GetInputVolume", {"inputName": name}).get("inputVolumeDb")
        if volume_db is not None and volume_db < LOW_VOLUME_DB:
            self._low_volume(client, name, volume_db)
        else:
            self._told.pop((name, "low"), None)

        if client.call("GetInputMute", {"inputName": name}).get("inputMuted"):
            self._tell_once(name, "muted", f"Your mic ({name}) is muted in OBS, so it isn't in your clips. "
                                           "Unmute it in OBS's Audio Mixer if that isn't on purpose.")
            self._watch_since.pop(name, None)  # a muted mic is silent - nothing more to find out
            return
        self._told.pop((name, "muted"), None)

        trouble = self._trouble.get(name)
        if trouble is not None and self._sound_since(name, trouble.since):
            self._recovered(name, trouble, f"Your mic ({name})")
            return
        if trouble is None:
            if self._silent_for(name, now) < self._dead_seconds:
                return
            device = self._device_id(client, name)
            level = self._device_peak(device, "input")
            if level and self._has_noise_gate(client, name):
                # The device hears the room; the gate keeps it out until someone talks.
                self._watch_since[name] = now
                return
            trouble = self._trouble[name] = _Trouble(now)
            trouble.device_level = level
            log.warning(f"Missing mic: no sound from '{name}' for {self._dead_seconds}s"
                        + (" (its device delivers none either)" if level == 0 else
                           " (its device has sound - OBS isn't getting it)" if level else ""))
        self._fix_or_tell(client, name, name, trouble, now, "input", self._mic_alert)

    def _low_volume(self, client, name, volume_db):
        """Put back only what ClipEm's peak guard turned down."""
        base = self._guard_base(self._input_uuid(client, name))
        if base is None:
            self._tell_once(name, "low", f"Your mic ({name}) is turned down to {volume_db:.0f} dB in OBS, so "
                                         "it's barely in your clips. Turn it up in OBS's Audio Mixer if that "
                                         "isn't on purpose.")
            return
        client.call("SetInputVolume", {"inputName": name, "inputVolumeMul": base})
        log.warning(f"Missing mic: the peak guard had '{name}' down at {volume_db:.1f} dB - set back to where it "
                    f"was (x{base:.3f}).")
        self._notify(f"ClipEm's peak guard had turned your mic ({name}) almost all the way down, so it was "
                     "missing from clips - ClipEm has turned it back up to where you had it.")

    @staticmethod
    def _input_uuid(client, name):
        try:
            inputs = client.call("GetInputList").get("inputs") or []
        except ObsWebSocketError:
            return None
        return next((i.get("inputUuid") for i in inputs if i.get("inputName") == name), None)

    def _mic_alert(self, name, trouble, repeat):
        start = f"Still no sound from your mic ({name})" if repeat else f"No sound is coming from your mic ({name})"
        cause = (" - not even background noise -" if trouble.device_level == 0 else "")
        return (f"{start}{cause}, so it's missing from clips. ClipEm reopened it, but it's still silent. Check "
                "it's plugged in and not muted on the device or in your system's sound settings - or choose "
                "another mic (also in Settings > Audio Devices).")

    @staticmethod
    def _has_noise_gate(client, name):
        try:
            filters = client.call("GetSourceFilterList", {"sourceName": name}).get("filters") or []
        except ObsWebSocketError:
            return False
        return any(f.get("filterKind") == NOISE_GATE_KIND and f.get("filterEnabled", True) for f in filters)

    # -- desktop audio -----------------------------------------------------------

    def _check_desktop(self, client, names, now):
        live = [name for name in names if not client.call("GetInputMute", {"inputName": name}).get("inputMuted")]
        if not live:
            self._tell_once(names[0], "muted", f"Your desktop audio ({names[0]}) is muted in OBS, so game and "
                                               "app sound isn't in your clips. Unmute it in OBS's Audio Mixer "
                                               "if that isn't on purpose.")
            for name in names:
                self._watch_since.pop(name, None)
            return
        self._told.pop((names[0], "muted"), None)

        trouble = self._trouble.get(DESKTOP)
        if trouble is not None and any(self._sound_since(name, trouble.since) for name in live):
            self._recovered(DESKTOP, trouble, f"Your desktop audio ({live[0]})")
            return
        if min(self._silent_for(name, now) for name in live) < DESKTOP_SILENT_SECONDS:
            return
        target = live[0]
        heard = self._heard_apps(self._device_id(client, target))
        if not heard:
            return  # nothing playing: silence is right
        if trouble is None:
            trouble = self._trouble[DESKTOP] = _Trouble(now)
            log.warning(f"Missing desktop audio: '{target}' hears nothing while {', '.join(heard)} "
                        f"{'is' if len(heard) == 1 else 'are'} playing sound.")
        trouble.apps = heard
        self._fix_or_tell(client, DESKTOP, target, trouble, now, "output", self._desktop_alert)

    def _desktop_alert(self, name, trouble, repeat):
        apps = ", ".join(trouble.apps) or "Apps"
        start = "Still no desktop audio" if repeat else "No desktop audio"
        return (f"{start} in clips: {apps} {'is' if len(trouble.apps) == 1 else 'are'} playing sound, but OBS's "
                f"Desktop Audio ({name}) hears nothing. ClipEm reopened it, but it's still silent. Check the "
                "output it records - or choose another (also in Settings > Audio Devices).")

    # -- fixing ----------------------------------------------------------------

    @staticmethod
    def _device_id(client, name):
        settings = client.call("GetInputSettings", {"inputName": name}).get("inputSettings", {})
        return settings.get("device_id") or DEFAULT_DEVICE

    def _fix_or_tell(self, client, key, name, trouble, now, flow, alert):
        if now < trouble.next_fix:
            return
        if trouble.attempts < FIX_ATTEMPTS:
            self._reopen(client, name)
            trouble.attempts += 1
            log.warning(f"Missing audio: '{name}' still silent - reopened the device "
                        f"(try {trouble.attempts} of {FIX_ATTEMPTS}).")
            trouble.since = now
            trouble.next_fix = now + RETRY_SECONDS
            return
        message = alert(name, trouble, trouble.told_at is not None)
        trouble.told_at = now
        log.warning(f"Missing audio: {message}")
        self._notify(message, self._picker(client, key, name, trouble, flow))
        self._reopen(client, name)  # keep trying between reminders
        trouble.since = now
        trouble.next_fix = now + ALERT_REPEAT_SECONDS

    # -- the user's pick ---------------------------------------------------------

    def _picker(self, client, key, name, trouble, flow):
        """The alert's device picker (detection_notices.notify's picker), or
        None if OBS can't list the devices."""
        try:
            items = client.call("GetInputPropertiesListPropertyItems",
                                {"inputName": name, "propertyName": "device_id"}).get("propertyItems") or []
        except ObsWebSocketError as exc:
            log.info(f"Missing audio: couldn't list the devices for '{name}': {exc}")
            return None
        devices = [{"value": item["itemValue"], "label": str(item.get("itemName") or item["itemValue"])}
                   for item in items
                   if isinstance(item.get("itemValue"), str) and item["itemValue"] and item.get("itemEnabled", True)]
        if not devices:
            return None
        current_id = self._device_id(client, name)
        current = next((d for d in devices if d["value"] == current_id), {"value": current_id, "label": current_id})
        if not trouble.suggested_done or trouble.suggested not in devices:
            trouble.suggested = self._suggest(devices, current_id, flow)
            trouble.suggested_done = True
        spec = {"kind": "mic" if flow == "input" else "output", "current": current,
                "suggested": trouble.suggested, "items": devices}
        return {"spec": spec, "on_pick": lambda value: self._picked(key, name, value)}

    def _suggest(self, devices, current_id, flow):
        """For a mic: the first other device delivering sound (the default
        one looked at first). Else - or for an output - the default device,
        if it isn't the current one already."""
        others = sorted((d for d in devices if d["value"] != current_id), key=lambda d: d["value"] != DEFAULT_DEVICE)
        if flow == "input":
            for device in others[:MAX_PROBED_DEVICES]:
                if self._device_peak(device["value"], "input"):
                    return device
        return next((d for d in others if d["value"] == DEFAULT_DEVICE), None)

    def _picked(self, key, name, device_id):
        """From the alert window's reader thread: switched on the next tick."""
        with self._lock:
            self._picks.append((key, name, device_id))

    def _switch_picked(self, client):
        with self._lock:
            picks, self._picks = self._picks, []
        for key, name, device_id in picks:
            try:
                client.call("SetInputSettings", {"inputName": name, "inputSettings": {"device_id": device_id},
                                                 "overlay": True})
            except ObsWebSocketError as exc:
                log.warning(f"Missing audio: couldn't switch '{name}' to '{device_id}': {exc}")
                self._notify(f"ClipEm couldn't switch {name} to the device you picked - choose it in "
                             "Settings > Audio Devices instead.")
                continue
            log.info(f"Missing audio: switched '{name}' to device '{device_id}' (picked by the user).")
            # A new device: watched afresh, as if nothing had gone wrong.
            self._trouble.pop(key, None)
            self._watch_since[name] = self._clock()

    @staticmethod
    def _reopen(client, name):
        """Re-applies its settings, which makes OBS reopen the device."""
        settings = client.call("GetInputSettings", {"inputName": name}).get("inputSettings", {})
        client.call("SetInputSettings", {"inputName": name, "inputSettings": settings, "overlay": True})

    def _recovered(self, key, trouble, what):
        del self._trouble[key]
        log.info(f"Missing audio: {what} has sound again"
                 + (f" after {trouble.attempts} fix(es)." if trouble.attempts else "."))
        if trouble.told_at is not None:
            self._notify(f"{what} is working again - it's back in your clips.")

    def _tell_once(self, name, problem, message):
        if (name, problem) in self._told:
            return
        self._told[(name, problem)] = self._clock()
        log.warning(f"Missing audio: {message}")
        self._notify(message)
