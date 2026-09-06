"""Vexa API states and local durable job states."""

LIVE = {"requested", "joining", "awaiting_admission", "needs_help", "active", "stopping"}
PENDING = {"queued", "joining", "recording", "finishing"}
