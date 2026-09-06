"""Extend the pinned image's supervisor configuration; no upstream source changes."""

import configparser
from pathlib import Path


def main():
    path = Path("/etc/supervisor/conf.d/vexa.conf")
    config = configparser.ConfigParser(interpolation=None)
    config.read(path)
    unused = {"agent-api", "terminal", "dashboard", "x11vnc", "websockify"}
    for name in unused:
        config.remove_section("program:" + name)
    for section in config.sections():
        if section.startswith("group:"):
            config[section]["programs"] = ",".join(
                p for p in config[section]["programs"].split(",") if p not in unused
            )
    config["program:pulseaudio-setup"]["command"] = "/usr/local/bin/kpi-vexa-audio"
    config["program:kpi-recorder"] = {
        "command": "/opt/venvs/kpi/bin/uvicorn kpi_recorder.vexa_worker:create_app "
        "--factory --host 0.0.0.0 --port 8095",
        "directory": "/opt/kpi-recorder",
        "autostart": "true",
        "autorestart": "true",
        "priority": "60",
        "startsecs": "10",
        "startretries": "10",
        "stopwaitsecs": "40",
        "stopasgroup": "false",
        "killasgroup": "true",
        "stdout_logfile": "/dev/stdout",
        "stderr_logfile": "/dev/stderr",
        "stdout_logfile_maxbytes": "0",
        "stderr_logfile_maxbytes": "0",
    }
    with path.open("w") as output:
        config.write(output)


if __name__ == "__main__":
    main()
