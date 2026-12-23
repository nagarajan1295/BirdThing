# House Party

iPhone → AirPlay → several Bluetooth smart speakers, in sync, on hardware already in the house.

```
iPhone ──AirPlay──> Mac mini: shairport-sync + snapserver (2 s buffer)
                      ├─ snapclient ─ BlueALSA ─ Bluetooth ─ speaker   (mini's radio)
                      └─ Wi-Fi ─ Pi: snapclient ─ BlueALSA ─ speaker   (Pi's radio)
```

The rule that matters: **one Bluetooth radio per speaker**, each machine close to its speaker, all on 5 GHz Wi-Fi.
Snapcast keeps the machines on one clock; the only remaining difference is each speaker's own internal delay,
which the calibration measures.

## Use

Control page: `http://<mini>:1790`

1. **Add a speaker**: put it in pairing mode, tap *Search*, pick the machine with the strongest signal.
2. **Calibrate**: pause music, start a phone voice memo, tap *Calibrate*, stand by each speaker when told, upload the memo.
3. AirPlay to **House Party**. Speakers connect by themselves and are released after 2 minutes of silence.

Each speaker takes two turns with its own pitch on an uneven 7 s click pattern, so one recording is enough (`calib.py`;
run it directly for the self test). The recording is deleted after analysis.

## Install

```sh
# on the snapserver machine
sudo ./install.sh server <user> "Mac mini=127.0.0.1,Bedroom Pi=192.168.1.29"
# on every other machine that drives a speaker
sudo ./install.sh speaker-host <snapserver-host> "roomloc-node.service"
```

Needs `bluez-alsa-utils` and `snapclient`; the server also needs `snapserver`, `shairport-sync`, `ffmpeg`, `numpy`.
The host must be only an A2DP *source*: on PipeWire machines disable WirePlumber's Bluetooth monitor, and where
`bluetoothd` runs with `--noplugin=a2dp`, lift that (`bluetooth-party.conf`).

The page and the agents (`:1791`) have no login. Keep them on the home network.

## Limits

- Stock Alexa cannot send a phone's Bluetooth audio to a multi-room group, which is why this exists.
- `fill.py` keeps the audio continuous through pauses, so the speakers never reopen their stream.
- Bluetooth speakers drift by a few ms; calibrate again if two rooms start to echo.
- Play/pause reacts after about 2 seconds. That is the buffer that keeps it clean.
