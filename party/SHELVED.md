# Shelved (2026-12-23)

Removed from both hosts. Kept here in case it is picked up again.

## Why
Each speaker has its own Bluetooth link with its own delay. The Echos never stayed
reliably in sync, and real music had lag and crackle. For synced playback,
Alexa's own multi-room group over Wi-Fi is what is in use instead.

## Where it stood
- Echo Show latency 96 ms, Echo Dot 0 ms (set by ear; per-connection only).
- Automatic calibration from a microphone in the room was planned, never completed.
- `pair_window.py` is a standalone pairing helper (not installed by `install.sh`).

## Restoring
1. Both hosts: `apt-get install --no-install-recommends snapserver snapclient shairport-sync bluez-alsa-utils libasound2-plugin-bluez`,
   then disable the stock `snapclient` and `shairport-sync` units (and `snapserver` on a speaker-only host).
2. A host that runs bluetoothd with `--noplugin=a2dp` also needs `bluetooth-party.conf`
   as `/etc/systemd/system/bluetooth.service.d/20-party-a2dp.conf`.
3. `./install.sh server <user> "<Label=host,...>"` and `./install.sh speaker-host <server>` (see README).
4. Pair the speakers again from the control page on port 1790.
