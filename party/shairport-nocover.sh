#!/bin/bash
# snapserver always passes --get-coverart; the base64 art then bloats every
# Server.GetStatus reply to ~240 KB, which the bedroom Pi polls every 2 s.
# Speakers have no screen, so drop it.
for a; do shift; [ "$a" = "--get-coverart" ] || set -- "$@" "$a"; done
# fill.py adds silence while AirPlay is quiet, so speakers keep their stream open
exec /usr/bin/shairport-sync "$@" > >(exec python3 /opt/party/fill.py)
