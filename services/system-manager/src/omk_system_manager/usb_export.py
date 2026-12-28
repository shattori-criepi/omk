"""Fixed-command asynchronous USB export controller."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json
import logging
import subprocess
import threading
import time
from zoneinfo import ZoneInfo

DATASETS = frozenset(("broute_power", "broute_cumulative_energy", "broute_interval_energy", "sen66", "ichijo_power_flow", "ble_environment", "ble_motion", "ble_contact", "ble_power"))
JST = ZoneInfo("Asia/Tokyo")
LOGGER = logging.getLogger(__name__)
PROBE_TIMEOUT = 10
# Allow for a polling interval, a queued probe and the start probe.
START_WINDOW_US = 3 * PROBE_TIMEOUT * 1_000_000
# Keep numbers comparable across boots, without following clock adjustments
# during a request. Microseconds fit in JavaScript's safe integer range.
_CLOCK_OFFSET_NS = time.time_ns() - time.monotonic_ns()


def _request_time_us() -> int:
    return (_CLOCK_OFFSET_NS + time.monotonic_ns()) // 1000


@dataclass
class UsbExportJob:
    state: str = "idle"
    started_at: str | None = None
    finished_at: str | None = None
    file_name: str | None = None
    error_code: str | None = None
    identity: str | None = None
    request_id: int | None = None

    def public(self) -> dict:
        return {key: value for key, value in self.__dict__.items() if value is not None}

class UsbExportController:
    def __init__(self, command: str) -> None:
        self.command, self.job, self.lock = command, UsbExportJob(), threading.Lock()
        self._closed_through = _request_time_us()

    def status(self) -> dict:
        try:
            result = subprocess.run([self.command, "--status"], capture_output=True, text=True, check=False, shell=False, timeout=PROBE_TIMEOUT)
            if result.returncode:
                return {"state": "error"}
            data = json.loads(result.stdout)
            if not isinstance(data, dict) or not isinstance(data.get("state"), str):
                return {"state": "error"}
            return {key: data.get(key) for key in ("state", "device", "filesystem", "label", "size", "free_space", "mount_state", "identity")}
        except (ValueError, TypeError, OSError, subprocess.SubprocessError):
            return {"state": "error"}

    def _request_window(self) -> tuple[int, int]:
        # Both issuance and admission use the host's monotonic clock under the
        # same lock. Once reported closed, even a queued POST cannot start.
        now = _request_time_us()
        return now, max(self._closed_through, now - START_WINDOW_US)

    def _probe(self) -> dict:
        usb = self.status()
        identity = usb.get("identity")
        same = identity and identity == self.job.identity
        if self.job.error_code == "unmount_failed":
            # Loss of visibility is not evidence that the device was removed.
            if usb["state"] == "not_present" or (identity and not same and usb["state"] in {"mounted", "available"}):
                self.job = UsbExportJob()
        elif self.job.state in {"succeeded", "failed"}:
            unmounted = usb["state"] == "available" and usb.get("mount_state") == "unmounted"
            if not same or (self.job.state == "succeeded" and not unmounted):
                self.job = UsbExportJob()
        return usb

    def snapshot(self) -> dict:
        # Never combine a pre-completion probe with a newly completed job.
        with self.lock:
            usb = self._probe()
            request_id, closed_through = self._request_window()
            return {"usb": usb, "export": self.job.public(), "request_id": request_id, "closed_through": closed_through}

    def start(self, from_date: str, to_date: str, datasets: list[str], expected_identity: str,
              request_id: int | None = None) -> bool:
        with self.lock:
            now, closed_through = self._request_window()
            # Discard a prior success even if this new submission has expired.
            # A replay of an already processed request must not erase a newer result.
            if self.job.state == "succeeded" and (request_id is None or self._closed_through < request_id <= now):
                self.job = UsbExportJob()
            if request_id is not None and not closed_through < request_id <= now:
                raise ValueError("request_expired")
            self._closed_through = now
            if self.job.state == "running":
                return False
            usb = self._probe()
            if usb["state"] not in {"available", "mounted"} or usb.get("identity") != expected_identity:
                raise ValueError("usb_changed")
            if self.job.error_code == "unmount_failed" and not (
                usb["state"] == "available" and usb.get("mount_state") == "unmounted"
            ):
                raise ValueError("unmount_failed")
            self.job = UsbExportJob("running", datetime.now(JST).isoformat(), identity=expected_identity, request_id=request_id)
            threading.Thread(target=self._run, args=(from_date, to_date, datasets, expected_identity), daemon=True).start()
            return True

    def _run(self, from_date: str, to_date: str, datasets: list[str], expected_identity: str) -> None:
        args = [self.command, "--from", from_date, "--to", to_date, "--expected-identity", expected_identity]
        for dataset in datasets: args += ["--dataset", dataset]
        try:
            result = subprocess.run(args, capture_output=True, text=True, check=False, shell=False, timeout=None)
            with self.lock:
                self.job.finished_at = datetime.now(JST).isoformat()
                if result.returncode == 0:
                    self.job.state = "succeeded"; self.job.file_name = Path(result.stdout.strip()).name
                    LOGGER.info("USB export completed")
                else:
                    self.job.state = "failed"; self.job.error_code = _safe_error_code(result.stderr)
                    LOGGER.warning("USB export failed: %s", self.job.error_code)
        except (OSError, subprocess.SubprocessError):
            with self.lock:
                self.job.state = "failed"; self.job.finished_at = datetime.now(JST).isoformat(); self.job.error_code = "export_failed"
                LOGGER.warning("USB export failed: export_failed")

def _safe_error_code(stderr: str) -> str:
    known = {"not_present", "ambiguous", "unsupported_filesystem", "identity_unavailable", "in_use",
             "usb_changed", "busy", "mount_not_writable", "export_failed", "sync_failed", "unmount_failed"}
    # Prefer the CLI's outer error over any nested helper messages.
    for line in stderr.splitlines():
        if line.startswith("ERROR: "):
            code = line.removeprefix("ERROR: ").partition(":")[0]
            return code if code in known else "export_failed"
    return next((code for code in known if code in stderr), "export_failed")
