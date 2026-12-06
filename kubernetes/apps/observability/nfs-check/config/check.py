"""Per-node NFS client check.

Every 30 seconds the main thread asks Nezuko for free space (statfs) through this node's shared NFS
client. A stalled client blocks that call forever, so a separate thread exports the time of the
last completed check plus the transport counters from this pod's own mountstats. The alert reads
the age of the last success; the transport counters show what the connection did around a stall.
"""

import json
import os
import sys
import threading
import time
import urllib.request

MOUNT = "/nfs"
INTERVAL = 30
NODE = os.environ["K8S_NODE_NAME"]
URL = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"].rstrip("/") + "/v1/metrics"
START_NS = time.time_ns()

state: dict[str, float | None] = {"last_success": None, "duration": None}
lock = threading.Lock()


def check_loop():
    while True:
        started = time.monotonic()
        os.statvfs(MOUNT)
        with lock:
            state["last_success"] = time.time()
            state["duration"] = time.monotonic() - started
        time.sleep(INTERVAL)


def transport():
    """Fields of the first xprt line under this pod's NFS mount, or None when absent."""
    in_mount = False
    with open("/proc/self/mountstats") as stats:
        for line in stats:
            if line.startswith("device "):
                in_mount = f" mounted on {MOUNT} " in line
            elif in_mount and line.strip().startswith("xprt:"):
                fields = line.split()
                if fields[1] != "tcp":
                    return None
                # tcp srcport bind_count connect_count connect_time idle_time sends recvs ...
                # srcport reads 0 even on a connected transport, so it is not exported.
                return {
                    "connects": int(fields[4]),
                    "idle": int(fields[6]),
                    "sends": int(fields[7]),
                    "receives": int(fields[8]),
                }
    return None


def gauge(name, value, now_ns):
    return {
        "name": name,
        "gauge": {"dataPoints": [{"timeUnixNano": str(now_ns), "asDouble": value}]},
    }


def counter(name, value, now_ns):
    point = {
        "startTimeUnixNano": str(START_NS),
        "timeUnixNano": str(now_ns),
        "asInt": str(value),
    }
    return {
        "name": name,
        "sum": {
            "aggregationTemporality": 2,
            "isMonotonic": True,
            "dataPoints": [point],
        },
    }


def metrics():
    now_ns = time.time_ns()
    with lock:
        last_success, duration = state["last_success"], state["duration"]
    result = []
    if last_success is not None:
        result.append(
            gauge("nfs_check_last_success_timestamp_seconds", last_success, now_ns)
        )
        result.append(gauge("nfs_check_duration_seconds", duration, now_ns))
    xprt = transport()
    if xprt is not None:
        result.append(gauge("nfs_check_transport_idle_seconds", xprt["idle"], now_ns))
        result.append(counter("nfs_check_transport_connects", xprt["connects"], now_ns))
        result.append(counter("nfs_check_transport_sends", xprt["sends"], now_ns))
        result.append(counter("nfs_check_transport_receives", xprt["receives"], now_ns))
    return result


def export_loop():
    resource = {
        "attributes": [
            {"key": "service.name", "value": {"stringValue": "nfs-check"}},
            {"key": "k8s.node.name", "value": {"stringValue": NODE}},
        ]
    }
    while True:
        payload = {
            "resourceMetrics": [
                {
                    "resource": resource,
                    "scopeMetrics": [
                        {"scope": {"name": "nfs-check"}, "metrics": metrics()}
                    ],
                }
            ]
        }
        request = urllib.request.Request(
            URL,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(request, timeout=10).close()
        except OSError as err:
            print(f"export failed: {err}", file=sys.stderr, flush=True)
        time.sleep(INTERVAL)


threading.Thread(target=export_loop, daemon=True).start()
check_loop()
