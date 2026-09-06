#!/bin/bash
set -e
/usr/local/bin/setup-pulseaudio-sinks.sh >/dev/null
if ! pactl list short sinks | cut -f2 | grep -qx kpi_playback; then
    pactl load-module module-null-sink sink_name=kpi_playback >/dev/null
fi
pactl set-default-sink kpi_playback
pactl set-sink-mute kpi_playback 0
pactl set-default-source virtual_mic
pactl set-source-mute virtual_mic 1
