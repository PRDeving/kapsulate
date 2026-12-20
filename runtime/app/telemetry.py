"""Export guest gauges over OTLP/gRPC, independently of the agents."""
import os
import subprocess
import time
from pathlib import Path


def cpu_sample():
    # Linux already counts guest and guest_nice in user and nice.
    with open("/proc/stat") as stats:
        ticks = [int(value) for value in stats.readline().split()[1:9]]
    return sum(ticks), ticks[3] + ticks[4]


def cpu_percent(previous, current):
    total = current[0] - previous[0]
    idle = current[1] - previous[1]
    if total <= 0:
        return 0.0
    return round(max(0, min(100, 100 * (total - idle) / total)), 1)


def sample(cpu):
    mem = {key: int(value.split()[0]) for key, value in
           (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
    disk = os.statvfs("/")
    active = subprocess.run(["systemctl", "is-active", "--quiet", "kapsulate.service"],
                            timeout=2, stdout=subprocess.DEVNULL).returncode == 0
    active = active and all(Path(name).is_socket() for name in
                            ("/run/kapsulate/user/supervisor.sock", "/run/kapsulate/user/runtime.sock"))
    return {
        "kapsulate.node.cpu.utilization": cpu / 100,
        "kapsulate.node.memory.usage": (mem["MemTotal"] - mem["MemAvailable"]) * 1024,
        "kapsulate.node.disk.usage": (disk.f_blocks - disk.f_bfree) * disk.f_frsize,
        "kapsulate.node.uptime": int(time.clock_gettime(time.CLOCK_BOOTTIME)),
        "kapsulate.runtime.active": int(active),
    }


UNITS = {
    "kapsulate.node.cpu.utilization": "1",
    "kapsulate.node.memory.usage": "By",
    "kapsulate.node.disk.usage": "By",
    "kapsulate.node.uptime": "s",
    "kapsulate.runtime.active": "1",
}


def snapshot(values):
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

    request = ExportMetricsServiceRequest()
    scope = request.resource_metrics.add().scope_metrics.add()
    scope.scope.name = "kapsulate.runtime"
    now = time.time_ns()
    for name, value in values.items():
        gauge = scope.metrics.add(name=name, unit=UNITS[name]).gauge
        point = gauge.data_points.add(time_unix_nano=now)
        if name == "kapsulate.node.cpu.utilization":
            point.as_double = value
        else:
            point.as_int = value
    return request
