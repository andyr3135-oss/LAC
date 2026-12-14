"""Read live counters for the web console without retaining host history."""
import os
import platform
from datetime import datetime
from pathlib import Path
from time import monotonic

from core import system


def cpu_ticks():
    with Path("/proc/stat").open() as stream:
        name, *fields = stream.readline().split()
    if name != "cpu" or len(fields) < 4:
        raise ValueError("CPU 카운터 원본을 읽을 수 없습니다.")
    counters = tuple(map(int, fields[:8]))
    return {"total": sum(counters), "idle": sum(counters[3:5])}


def network_bytes():
    received = sent = 0
    with Path("/proc/net/dev").open() as stream:
        for line in stream:
            name, separator, counters = line.rpartition(":")
            if not separator or name.strip() == "lo":
                continue
            fields = counters.split()
            received += int(fields[0])
            sent += int(fields[8])
    return {"received": received, "sent": sent}


def root_usage():
    fs = os.statvfs("/")
    used = fs.f_blocks - fs.f_bfree
    available = fs.f_bavail
    if used + available <= 0:
        raise ValueError("루트 파일시스템 용량을 읽을 수 없습니다.")
    return {"used": used * fs.f_frsize, "available": available * fs.f_frsize,
            "percent": round(100 * used / (used + available), 1)}


def swap():
    with Path("/proc/meminfo").open() as stream:
        values = {line.split(":")[0]: int(line.split()[1])
                  for line in stream if line.startswith(("SwapTotal:", "SwapFree:"))}
    return {"total": values["SwapTotal"], "used": values["SwapTotal"] - values["SwapFree"]}


def host_identity():
    # The deployment target uses /etc/os-release. Keep a kernel fallback if unavailable.
    release = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key == "PRETTY_NAME":
                release[key] = value.strip('"')
    except OSError:
        pass
    return {"os": release.get("PRETTY_NAME", platform.system()), "kernel": platform.release()}


def snapshot():
    sample = {"time": monotonic(), "clock": datetime.now().astimezone().strftime("%H:%M:%S")}
    for name, collector in (("cpu", cpu_ticks), ("memory", system.memory_usage),
                            ("network", network_bytes), ("disk", root_usage), ("swap", swap),
                            ("load", lambda: os.getloadavg()[0]), ("uptime", system.uptime_seconds)):
        try:
            sample[name] = collector()
        except (OSError, ValueError, KeyError, IndexError):
            sample[name] = None
    return sample
