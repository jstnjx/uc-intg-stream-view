"""Lightweight Linux diagnostics, without extra native dependencies."""
from __future__ import annotations

import os
import time
from pathlib import Path


class HostPerformance:
    def __init__(self):
        self._previous_cpu = None
        self._previous_process = None

    def sample(self) -> dict:
        data = {"cpu_percent": None, "memory_used_bytes": None,
                "memory_total_bytes": None, "integration_cpu_percent": None,
                "integration_rss_bytes": None, "logical_cpus": os.cpu_count()}
        try:
            fields = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
            total = sum(fields)
            idle = fields[3] + fields[4]
            if self._previous_cpu:
                delta = total - self._previous_cpu[0]
                if delta > 0:
                    data["cpu_percent"] = round(100 * (1 - (idle - self._previous_cpu[1]) / delta), 1)
            self._previous_cpu = (total, idle)
        except (OSError, ValueError, IndexError):
            pass
        try:
            mem = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, value = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    mem[key] = int(value.split()[0]) * 1024
            data["memory_total_bytes"] = mem["MemTotal"]
            data["memory_used_bytes"] = mem["MemTotal"] - mem["MemAvailable"]
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    data["integration_rss_bytes"] = int(line.split()[1]) * 1024
                    break
        except (OSError, ValueError, IndexError, KeyError):
            pass
        now, cpu = time.monotonic(), time.process_time()
        if self._previous_process:
            elapsed = now - self._previous_process[0]
            if elapsed > 0:
                data["integration_cpu_percent"] = round(100 * (cpu - self._previous_process[1]) / elapsed, 1)
        self._previous_process = now, cpu
        return data
