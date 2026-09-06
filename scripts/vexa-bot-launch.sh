#!/bin/bash
set -eu
export NODE_OPTIONS="${NODE_OPTIONS:-} --require=/opt/kpi-recorder/deploy/vexa-kiosk.cjs"
exec /usr/local/bin/vexa-bot-launch "$@"
