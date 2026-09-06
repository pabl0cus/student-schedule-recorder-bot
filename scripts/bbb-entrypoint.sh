#!/usr/bin/env bash
set -euo pipefail
pulseaudio --start --exit-idle-time=-1
pactl load-module module-null-sink sink_name=kpi_record sink_properties=device.description=KPIRecorder >/dev/null
pactl set-default-sink kpi_record
export PULSE_SINK=kpi_record
if [ "$#" -gt 0 ]; then
  exec xvfb-run -a -s '-screen 0 1280x720x24 -nolisten tcp' "$@"
fi
exec xvfb-run -a -s '-screen 0 1280x720x24 -nolisten tcp' \
  uvicorn kpi_recorder.bbb_worker:create_app --factory --host 0.0.0.0 --port 8090 --no-access-log
