from __future__ import annotations

from dataclasses import replace
import asyncio
import json
import logging
import math
import os
from threading import Lock, RLock
from time import monotonic
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import paho.mqtt.client as mqtt

from .models import DecodedAdvertisement, RegisteredSensor, now_iso
from .native_nodes import NODE_AVAILABLE_SECONDS, NativeNodeControl, native_registration
from .node_registry import NodeRegistry
from .omk_node import decode as decode_omk_node
from .registry import RegistryError, SensorRegistry
from .switchbot import METER_SERVICE_UUID, decode, device_key_for, unconfirmed_model_options, unconfirmed_registration_candidate

LOGGER = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
ENVIRONMENT_PUBLISH_INTERVAL_SECONDS = 10.0
STATE_PUBLISH_INTERVAL_SECONDS = 10.0
POWER_PUBLISH_INTERVAL_SECONDS = 10.0
BATCH_MAX_AGE_MS = 30_000
DIRECT_FRESHNESS_SECONDS = 30.0
# Discovery advertises every 80–100 ms; use the existing direct BLE tolerance.
NODE_DISCOVERY_FRESHNESS_SECONDS = DIRECT_FRESHNESS_SECONDS
# Relay and SEN66 normally send every 10 s. Allow six intervals of loss;
# SEN66 firmware also considers measurements stale after 60 s.
NODE_RELAY_FRESHNESS_SECONDS = 60.0
NODE_SENSOR_FRESHNESS_SECONDS = 60.0
NODE_CAPABILITY_NAMES = ((1 << 0, "ble_scan"), (1 << 1, "sen66"))


def _fresh_node_timestamp(value: Any, now: datetime, seconds: float, *, inclusive: bool = True) -> bool:
    if not isinstance(value, str):
        return False
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            return False
        age = (now - timestamp).total_seconds()
        return 0 <= age and (age <= seconds if inclusive else age < seconds)
    except (ValueError, TypeError, OverflowError):
        return False


class BleManager(NativeNodeControl):
    def __init__(
        self,
        registry: SensorRegistry,
        mqtt_client: mqtt.Client | None = None,
        now_provider: Callable[[], datetime] | None = None,
        monotonic_provider: Callable[[], float] | None = None,
        node_registry: NodeRegistry | None = None,
    ) -> None:
        self.registry = registry
        self.node_registry = node_registry
        # Observations run continuously for registered-sensor health. Setup
        # candidate order and candidate payloads are deliberately separate:
        # updates never affect position during a session.
        self.observations: dict[str, DecodedAdvertisement] = {}
        self.node_observations: dict[str, DecodedAdvertisement] = {}
        self._last_relay_state_observed: dict[str, float] = {}
        self._previous_motion_state: dict[str, int] = {}
        self._previous_contact_state: dict[str, int] = {}
        self._last_environment_publish_at: dict[str, float] = {}
        self._last_state_publish_at: dict[str, float] = {}
        self._previous_switch_state: dict[str, int] = {}
        self._last_power_publish_at: dict[str, float] = {}
        self._last_direct_observation_at: dict[str, float] = {}
        self._last_canonical_source: dict[str, str] = {}
        self.setup_candidates: dict[str, DecodedAdvertisement] = {}
        self._setup_candidate_order: list[str] = []
        self.scanning = False
        self._scanner: Any = None
        self._timeout_task: asyncio.Task[None] | None = None
        self._mqtt = mqtt_client
        self._advertisement_lock = Lock()
        # Both registries share the ID namespace. Take this lock first when
        # a BLE write also needs the advertisement lock.
        self._node_registration_lock = RLock()
        self._node_control_init()
        self.offline_seconds = int(os.getenv("OMK_BLE_OFFLINE_SECONDS", "900"))
        self._now_provider = now_provider or (lambda: datetime.now(timezone.utc))
        self._monotonic_provider = monotonic_provider or monotonic

    async def start_scan(self, timeout_seconds: int = 60) -> None:
        await self.start_collection()
        self.begin_setup_session()
        self.scanning = True
        if self._timeout_task:
            self._timeout_task.cancel()
        self._timeout_task = asyncio.create_task(self._stop_after(timeout_seconds))

    async def start_collection(self) -> None:
        """Keep passive reception active; only setup candidate exposure is temporary."""
        if self._scanner:
            return
        try:
            from bleak import BleakScanner
            self._scanner = BleakScanner(detection_callback=self._on_detection)
            await self._scanner.start()
        except Exception as error:
            LOGGER.warning("BLE scan could not start: %s", error)
            raise RuntimeError("Bluetooth adapter or BlueZ is unavailable") from error

    async def pause_collection(self) -> None:
        """Release the adapter before the official provisioning client scans."""
        if self._scanner is None:
            return
        try:
            await self._scanner.stop()
        finally:
            self._scanner = None

    async def _stop_after(self, seconds: int) -> None:
        await asyncio.sleep(seconds)
        await self.stop_scan()

    async def stop_scan(self) -> None:
        if self._timeout_task and self._timeout_task is not asyncio.current_task():
            self._timeout_task.cancel()
        self.scanning = False

    def begin_setup_session(self) -> None:
        """Reset only setup candidates; passive observations remain intact."""
        self.setup_candidates.clear()
        self._setup_candidate_order.clear()

    def _on_detection(self, device: Any, advertisement: Any) -> None:
        try:
            decoded = decode_omk_node(advertisement.rssi, advertisement.service_data, now_iso(), device.address)
            if decoded is None:
                decoded = decode(device.address, advertisement.rssi, advertisement.manufacturer_data,
                                 advertisement.service_data, self._ble_received_at(),
                                 model_hint=self._registered_model_hint(device.address, advertisement.manufacturer_data))
            if decoded:
                self.record_advertisement(decoded)
        except Exception:
            # A malformed packet must not prevent later BlueZ callbacks.
            LOGGER.exception("Ignoring malformed BLE advertisement")

    def record_advertisement(self, decoded: DecodedAdvertisement, *, source: str = "direct",
                             relay_node_id: str | None = None, age_ms: int = 0,
                             received_mono: float | None = None) -> None:
        """Record an advertisement without ever reordering setup candidates."""
        # BlueZ and MQTT callbacks run on separate threads.
        with self._advertisement_lock:
            sensor = next((item for item in self.registry.list() if item.device_key == decoded.device_key), None)
            if source == "direct":
                previous = self.observations.get(decoded.device_key)
                # Keep reporting the last valid measurement when decoding fails.
                if (sensor is None or previous is None or self._observation_is_valid(decoded, sensor)
                        or not self._observation_is_valid(previous, sensor)):
                    self.observations[decoded.device_key] = decoded
            if source == "direct" and decoded.model == "omk_node":
                self.node_observations[decoded.values["node_id"]] = decoded
            if source == "direct" and self.scanning and sensor is None:
                if decoded.device_key not in self.setup_candidates:
                    self._setup_candidate_order.append(decoded.device_key)
                # Always replace the complete snapshot: RSSI, receive time, values,
                # raw packet, and visual highlighting all use the latest packet.
                self.setup_candidates[decoded.device_key] = decoded
            self._publish_if_registered(decoded, sensor, source=source, relay_node_id=relay_node_id, age_ms=age_ms,
                                        received_mono=received_mono)

    def node_list(self) -> list[dict[str, Any]]:
        now = self._now_provider()
        persisted = self.node_registry.list() if self.node_registry else {}
        ids = sorted(set(persisted) | set(self.node_observations))
        result = []
        for node_id in ids:
            item = dict(persisted.get(node_id, {"node_id": node_id}))
            seen = self.node_observations.get(node_id)
            if seen:
                item.update({"capabilities": seen.values["capabilities"], "ble_state": seen.values["provisioning_state"],
                             "last_seen": seen.received_at, "ble_address": seen.raw.get("ble_address"),
                             "source": "omk_discovery"})
            elif isinstance(item.get("capabilities"), int):
                item["capabilities"] = [name for bit, name in NODE_CAPABILITY_NAMES if item["capabilities"] & bit]
            item["registration_state"] = item.get("registration_state", item.get("ble_state", "unregistered"))
            native = native_registration(item) or "activity_boot_id" in item
            item["relay_active"] = _fresh_node_timestamp(item.get("relay_last_seen_at"), now,
                NODE_AVAILABLE_SECONDS if native else NODE_RELAY_FRESHNESS_SECONDS, inclusive=not native)
            item["online"] = (
                bool(not native and seen and _fresh_node_timestamp(seen.received_at, now, NODE_DISCOVERY_FRESHNESS_SECONDS))
                or _fresh_node_timestamp(item.get("heartbeat_last_seen_at"), now, NODE_AVAILABLE_SECONDS, inclusive=False)
                or item["relay_active"]
                or _fresh_node_timestamp(item.get("sen66_last_seen_at"), now,
                    NODE_AVAILABLE_SECONDS if native else NODE_SENSOR_FRESHNESS_SECONDS, inclusive=not native)
            )
            item["attached_sensors"] = ["SEN66"] if "sen66" in item.get("connected_sensors", []) else []
            result.append(item)
        return result

    @staticmethod
    def _node_id_valid(value: Any) -> bool:
        return isinstance(value, str) and len(value) == 12 and all(char in "0123456789abcdef" for char in value)

    @staticmethod
    def _logical_id_valid(value: Any) -> bool:
        return isinstance(value, str) and 1 <= len(value) <= 48 and all(char.isascii() and (char.isalnum() or char in "-_") for char in value)

    def _logical_id_owner(self, logical_id: str, *, excluding_node_id: str | None = None) -> str | None:
        if self.node_registry is None:
            return None
        for node_id, node in self.node_registry.list().items():
            if node_id != excluding_node_id and logical_id in self._reserved_ids(node):
                return node_id
        return None

    def _node_logical_ids(self) -> set[str]:
        if self.node_registry is None:
            return set()
        return {name for node in self.node_registry.list().values() for name in self._reserved_ids(node)}

    def _check_logical_id_against_ble(self, logical_id: str) -> None:
        if any(sensor.sensor_id == logical_id for sensor in self.registry.list()):
            raise RegistryError("このIDはBLEセンサのOMK センサIDとして使用中です。別のLogical IDを入力してください。")

    def _conflicts_with_ble(self, current: dict[str, Any], logical_id: str) -> bool:
        # Existing duplicate registrations must still accept heartbeats and
        # allow the owner to change or clear the ID.
        if current.get("logical_id") == logical_id:
            return False
        try:
            self._check_logical_id_against_ble(logical_id)
        except RegistryError as error:
            LOGGER.warning("Ignoring Node registration for logical_id=%s: %s", logical_id, error)
            return True
        return False

    def _check_sensor_id(self, sensor_id: str, device_key: str | None = None) -> None:
        if self._logical_id_owner(sensor_id) is None:
            return
        if device_key is not None and any(sensor.device_key == device_key and sensor.sensor_id == sensor_id
                                          for sensor in self.registry.list()):
            return  # Editing other fields on a pre-existing duplicate.
        raise RegistryError("このIDはNodeのLogical IDとして使用中または予約中です。別のOMK センサIDを入力してください。")

    def request_node_registration(self, node_id: str, logical_id: str) -> dict[str, Any]:
        if not self._node_id_valid(node_id) or not self._logical_id_valid(logical_id):
            raise ValueError("invalid node_id or logical_id")
        with self._node_registration_lock:
            current = next((item for item in self.node_list() if item["node_id"] == node_id), None)
            if current is None:
                raise KeyError(node_id)
            if current.get("registration_state") not in {"provisioned", "registered"}:
                raise ValueError("node Wi-Fi provisioning is not complete")
            owner = self._logical_id_owner(logical_id, excluding_node_id=node_id)
            if owner is not None:
                raise ValueError(f"logical_id is already assigned to node {owner}")
            self._check_logical_id_against_ble(logical_id)
            if native_registration(current):
                self._request_native_registration(current, logical_id)
                return {"node_id": node_id, "logical_id": logical_id, "status": "request_sent"}
            if not self._mqtt:
                raise RuntimeError("MQTT client is unavailable")
            payload = json.dumps({"protocol_version": 1, "logical_id": logical_id})
            info = self._mqtt.publish(f"omk/node/{node_id}/registration/config", payload, qos=1, retain=False)
            if getattr(info, "rc", mqtt.MQTT_ERR_SUCCESS) != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("MQTT publish failed")
            if self.node_registry:
                self.node_registry.update(node_id, requested_logical_id=logical_id, request_state="request_sent",
                                          registration_revoked=False)
        return {"node_id": node_id, "logical_id": logical_id, "status": "request_sent"}

    def handle_node_mqtt(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        parts = topic.split("/")
        if self.node_registry is None or len(parts) < 4 or parts[:2] != ["omk", "node"] or not self._node_id_valid(parts[2]):
            return
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            LOGGER.warning("Ignoring invalid OMK Node MQTT JSON")
            return
        if not isinstance(value, dict) or type(value.get("protocol_version")) is not int or value.get("node_id") != parts[2]:
            return
        if value["protocol_version"] == 2:
            self._handle_native_report(parts, value, retain=retain)
            return
        if (value["protocol_version"] != 1 or len(parts) != 5 or parts[3] != "registration"
                or parts[4] not in {"status", "ack"}):
            LOGGER.warning("Ignoring invalid OMK Node MQTT fields")
            return
        if parts[4] == "status":
            state = value.get("registration_state")
            capabilities = value.get("capabilities")
            connected_sensors = value.get("connected_sensors", [])
            if (state not in ("provisioned", "registered") or not isinstance(capabilities, int) or
                    not isinstance(connected_sensors, list) or any(sensor != "sen66" for sensor in connected_sensors)):
                return
            status_values = {"protocol_version": 1, "capabilities": capabilities,
                             "connected_sensors": connected_sensors, "registration_state": state,
                             "mqtt_status_seen_at": now_iso()}
            with self._node_registration_lock:
                current = self.node_registry.list().get(parts[2], {})
                if native_registration(current):
                    return
                if state == "provisioned":
                    self.node_registry.clear_registration(parts[2], **status_values)
                else:
                    # New firmware supplies its NVS identity on every connect.
                    # Legacy registered status omits it: preserve the saved ID.
                    if "logical_id" in value:
                        logical_id = value["logical_id"]
                        if not self._logical_id_valid(logical_id):
                            LOGGER.warning("Ignoring invalid OMK Node status logical_id for node_id=%s", parts[2])
                            return
                        if current.get("registration_revoked"):
                            LOGGER.info("Ignoring retained registration status after removal for node_id=%s", parts[2])
                            return
                        owner = self._logical_id_owner(logical_id, excluding_node_id=parts[2])
                        if owner is not None:
                            LOGGER.error("Ignoring duplicate OMK Node status logical_id=%s from node_id=%s; already assigned to node_id=%s",
                                         logical_id, parts[2], owner)
                            return
                        # A pending edit is still completed only by its ACK.
                        if current.get("requested_logical_id") is None:
                            if self._conflicts_with_ble(current, logical_id):
                                return
                            status_values["logical_id"] = logical_id
                    self.node_registry.update(parts[2], **status_values)
            return
        logical_id = value.get("logical_id")
        if value.get("registration_state") != "registered" or not self._logical_id_valid(logical_id):
            return
        with self._node_registration_lock:
            current = self.node_registry.list().get(parts[2], {})
            if native_registration(current):
                return
            if current.get("registration_revoked"):
                LOGGER.info("Ignoring retained registration ACK after removal for node_id=%s", parts[2])
                return
            requested = current.get("requested_logical_id")
            if requested is not None and requested != logical_id:
                LOGGER.warning("Ignoring stale registration ACK for node_id=%s", parts[2])
                return
            owner = self._logical_id_owner(logical_id, excluding_node_id=parts[2])
            if owner is not None:
                LOGGER.error("Ignoring duplicate OMK Node logical_id=%s from node_id=%s; already assigned to node_id=%s",
                             logical_id, parts[2], owner)
                return
            if self._conflicts_with_ble(current, logical_id):
                return
            self.node_registry.update(parts[2], protocol_version=1, logical_id=logical_id,
                                      registration_state="registered", request_state="registered",
                                      requested_logical_id=None, ack_seen_at=now_iso(), registration_revoked=False)

    def _handle_raw_sen66(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        """Authorize raw SEN66 once, before any shared-topic subscriber sees it."""
        parts = topic.split("/")
        if (retain or len(parts) != 4 or parts[0] != "omk-relay" or parts[2:] != ["sen66", "raw"]
                or self.node_registry is None):
            return
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        node_id = parts[1]
        if not isinstance(value, dict) or not self._node_id_valid(node_id):
            return
        with self._node_registration_lock:
            node = self.node_registry.list().get(node_id, {})
            logical_id = value.get("device_id")
            if (node.get("registration_state") != "registered" or not self._logical_id_valid(logical_id)
                    or node.get("logical_id") != logical_id or node.get("registration_revoked")
                    or ("desired_revision" not in node and node.get("requested_logical_id"))
                    or value.get("revision") != node.get("revision")
                    or ("desired_revision" in node and
                        (node["desired_revision"] != value.get("revision") or node.get("desired_logical_id") != logical_id))):
                return
            fields = {}
            if not self._accept_telemetry(node_id, node, value, "sen66", fields):
                return
            self.node_registry.update(node_id, **fields)
            # The same lock serializes revocation/reassignment with this QoS 0
            # handoff. Preserve the payload; all public consumers see this gate.
            self._publish_node(f"omk/{logical_id}/sen66", payload, qos=0, retain=False)
        self.refresh_node_availability()

    def handle_sen66_mqtt(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        if topic.startswith("omk-relay/"):
            self._handle_raw_sen66(topic, payload, retain=retain)
            return
        # Legacy Nodes publish directly. A canonical echo cannot advance v2 liveness.
        parts = topic.split("/")
        if len(parts) != 3 or parts[0] != "omk" or parts[2] != "sen66" or self.node_registry is None:
            return
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(value, dict) or value.get("device_id") != parts[1]:
            return
        if value.get("protocol_version") == 2:
            return
        with self._node_registration_lock:
            for node_id, node in self.node_registry.list().items():
                if node.get("logical_id") == parts[1] and not native_registration(node):
                    self.node_registry.update(node_id, sen66_last_seen_at=now_iso())

    def remove_node_registration(self, node_id: str) -> dict[str, Any]:
        if not self._node_id_valid(node_id) or self.node_registry is None:
            raise KeyError(node_id)
        with self._node_registration_lock:
            node = self.node_registry.list().get(node_id)
            if node is None:
                raise KeyError(node_id)
            if native_registration(node):
                self._remove_native_registration(node)
                return {"node_id": node_id, "status": "removed"}
            self.node_registry.clear_registration(node_id, registration_state="provisioned",
                                                  registration_revoked=True, removed_at=now_iso())
            if self._mqtt:
                payload = json.dumps({"protocol_version": 1, "logical_id": None})
                info = self._mqtt.publish(f"omk/node/{node_id}/registration/config", payload, qos=1, retain=True)
                if getattr(info, "rc", mqtt.MQTT_ERR_SUCCESS) != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError("MQTT publish failed")
        return {"node_id": node_id, "status": "removed"}

    def _ble_received_at(self) -> str:
        return self._now_provider().astimezone(JST).isoformat(timespec="milliseconds")

    def handle_relay_mqtt(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        """Reconstruct a raw observation and use the normal SwitchBot decoder."""
        if len(payload) > 1024:
            LOGGER.warning("Ignoring oversized relay MQTT payload topic=%s", topic)
            return
        parts = topic.split("/")
        if len(parts) != 4 or parts[0] != "omk-relay" or parts[2:] != ["ble", "raw"]:
            return
        relay_node_id = parts[1]
        if not self._node_id_valid(relay_node_id):
            LOGGER.warning("Ignoring relay MQTT with invalid Node ID topic=%s", topic)
            return
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            LOGGER.warning("Ignoring invalid relay MQTT JSON topic=%s", topic)
            return
        if not isinstance(value, dict):
            LOGGER.warning("Ignoring non-object relay MQTT payload topic=%s", topic)
            return
        batch = "batch_v" in value
        if batch:
            if (type(value["batch_v"]) is not int or value["batch_v"] != 1
                    or value.get("protocol_version") != 2 or "boot_id" not in value
                    or value.get("relay_node_id") != relay_node_id or retain or not self.node_registry):
                return
            rows = self._parse_batch(value.get("rows"))
            if not rows:
                return
        else:
            if len(payload) > (512 if value.get("protocol_version") == 1 else 768):
                return
            observation = self._parse_relay_observation(value, relay_node_id)
            if observation is None:
                return
            rows = [(0, observation)]
        received_mono = self._monotonic_provider()
        received = self._ble_received_at()
        # Full native envelopes share boot history with SEN66 and heartbeat.
        # Earlier BLE relays provide only identity and advertisement fields.
        native_envelope = value["protocol_version"] == 2 and "boot_id" in value
        if native_envelope and self.node_registry:
            with self._node_registration_lock:
                node = self.node_registry.list().get(relay_node_id, {})
                fields = {}
                if retain or not self._accept_telemetry(relay_node_id, node, value, "relay", fields):
                    return
                self.node_registry.update(relay_node_id, **fields)
        for age_ms, (address, rssi, manufacturer_data, service_data) in rows:
            decoded = decode(address, rssi, manufacturer_data, service_data, received,
                             model_hint=self._registered_model_hint(address, manufacturer_data))
            if decoded is None or decoded.sensor_type == "unknown":
                continue
            if self.node_registry and not native_envelope:
                self.node_registry.update(relay_node_id, relay_last_seen_at=received)
            self.record_advertisement(decoded, source="relay", relay_node_id=relay_node_id, age_ms=age_ms,
                                      received_mono=received_mono)

    @staticmethod
    def _parse_batch(rows: Any) -> list:
        if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
            return []
        observations = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 5:
                return []
            address, rssi, age, md, sd = row
            if (not BleManager._node_id_valid(address) or type(rssi) is not int or not -127 <= rssi <= 20
                    or type(age) is not int or not 0 <= age <= BATCH_MAX_AGE_MS or not (md or sd)
                    or any(not isinstance(x, str) or len(x) > 62 or len(x) % 2
                           or any(c not in "0123456789abcdef" for c in x) for x in (md, sd))):
                return []
            observations.append((age, (address, rssi, {0x0969: bytes.fromhex(md)} if md else {},
                                        {METER_SERVICE_UUID: bytes.fromhex(sd)} if sd else {})))
        return sorted(observations, key=lambda item: -item[0])

    @staticmethod
    def _parse_relay_observation(value: dict[str, Any], relay_node_id: str) -> tuple[str, int, dict[int, bytes], dict[str, bytes]] | None:
        version = value.get("protocol_version")
        if isinstance(version, bool) or version not in (1, 2) or value.get("relay_node_id") != relay_node_id:
            return None
        if version == 2 and value.get("node_id") != relay_node_id:
            return None
        address, rssi = value.get("ble_address"), value.get("rssi")
        if (not isinstance(address, str) or len(address) != 12 or any(char not in "0123456789abcdef" for char in address) or
                isinstance(rssi, bool) or not isinstance(rssi, int) or not -127 <= rssi <= 20):
            return None
        manufacturer_values, service_values = value.get("manufacturer_data"), value.get("service_data")
        if not isinstance(manufacturer_values, list) or not isinstance(service_values, list) or len(manufacturer_values) > 4 or len(service_values) > 4:
            return None
        manufacturer_data: dict[int, bytes] = {}
        service_data: dict[str, bytes] = {}
        def parse_hex(raw: Any, maximum: int = 31) -> bytes | None:
            if not isinstance(raw, str) or len(raw) > maximum * 2 or len(raw) % 2 or any(char not in "0123456789abcdef" for char in raw): return None
            try: return bytes.fromhex(raw)
            except ValueError: return None
        for item in manufacturer_values:
            if not isinstance(item, dict) or isinstance(item.get("company_id"), bool) or not isinstance(item.get("company_id"), int) or not 0 <= item["company_id"] <= 0xffff:
                return None
            data = parse_hex(item.get("data"))
            if data is None or item["company_id"] in manufacturer_data: return None
            manufacturer_data[item["company_id"]] = data
        for item in service_values:
            uuid = item.get("uuid") if isinstance(item, dict) else None
            data = parse_hex(item.get("data")) if isinstance(item, dict) else None
            if not isinstance(uuid, str) or uuid.lower() != "0000fd3d-0000-1000-8000-00805f9b34fb" or data is None or uuid.lower() in service_data: return None
            service_data[uuid.lower()] = data
        if not manufacturer_data and not service_data: return None
        return address, rssi, manufacturer_data, service_data

    def _registered_model_hint(self, address: str, manufacturer_data: dict[int, bytes]) -> str | None:
        """Use immutable registry metadata only after deriving the normal key."""
        try:
            device_key = device_key_for(address, manufacturer_data)
            sensor = next((item for item in self.registry.list() if item.device_key == device_key), None)
        except Exception as error:
            LOGGER.error("Cannot read BLE registry for model hint: %s", error)
            return None
        return sensor.model if sensor else None

    @staticmethod
    def _environment_values_valid(temperature_c: Any, humidity: Any) -> bool:
        return (not isinstance(temperature_c, bool) and isinstance(temperature_c, (int, float)) and
                math.isfinite(temperature_c) and -20.0 <= temperature_c <= 60.0 and
                not isinstance(humidity, bool) and isinstance(humidity, int) and 0 <= humidity <= 100)

    @staticmethod
    def _observation_is_valid(advertisement: DecodedAdvertisement, sensor: RegisteredSensor) -> bool:
        return (bool(advertisement.values) and advertisement.sensor_type != "unknown"
                and advertisement.model == sensor.model and advertisement.sensor_type == sensor.sensor_type)

    def registered_list(self) -> list[dict[str, Any]]:
        """Join immutable registry settings with in-memory latest observations."""
        now = self._now_provider()
        with self._node_registration_lock:
            sensors = self.registry.list()
            try:
                node_ids = self._node_logical_ids()
            except RuntimeError:
                # A broken Node registry must not hide BLE reception or prevent
                # deletion. Registration and ID changes still fail closed.
                node_ids = set()
        result = []
        for sensor in sensors:
            item = sensor.as_dict()
            if sensor.sensor_id in node_ids:
                item["logical_id_conflict"] = True
            seen = self.observations.get(sensor.device_key)
            if not seen:
                item["latest"] = None
                item["online"] = False
                item["status"] = "unreceived"
            else:
                item["latest"] = {
                    "received_at": seen.received_at,
                    "rssi": seen.rssi,
                    "values": seen.values,
                }
                try:
                    age = (now - datetime.fromisoformat(seen.received_at).astimezone(timezone.utc)).total_seconds()
                    item["online"] = age <= self.offline_seconds
                except ValueError:
                    item["online"] = False
                item["status"] = "normal" if item["online"] else "offline"
                if not self._observation_is_valid(seen, sensor):
                    item["latest"]["values"] = {}
                    item["status"] = "unrecognized"
            result.append(item)
        return result

    def candidate_list(self) -> list[dict[str, Any]]:
        registered_keys = {item.device_key for item in self.registry.list()}
        items = []
        for device_key in self._setup_candidate_order:
            candidate = self.setup_candidates.get(device_key)
            if candidate is None:
                continue
            # Registration can occur while an API response is in flight.
            if candidate.device_key in registered_keys:
                continue
            # Nodes have their own authoritative /api/nodes management flow.
            # It covers provisioning, relay-only operation, and later SEN66
            # registration, so Node advertisements never belong in the BLE
            # sensor candidate API.
            if candidate.model == "omk_node":
                continue
            item = candidate.as_dict()
            item["identifier_suffix"] = candidate.device_key[-4:].upper()
            item["highlight"] = "value_changed" if candidate.values else None
            unconfirmed = unconfirmed_model_options(candidate)
            if unconfirmed:
                model, preview = next(iter(unconfirmed.items()))
                item["manual_registration_models"] = [model]
                # This is a UI-only interpretation for an operator to compare
                # with the physical device. Keep candidate.model/values unknown
                # so it cannot become telemetry, registry state, or a model ID.
                item["unconfirmed_preview"] = {"model": model, "values": preview.values}
            items.append(item)
        return items

    def _registration_candidate(self, device_key: str, confirmed_model: str | None = None) -> DecodedAdvertisement:
        candidate = self.setup_candidates.get(device_key)
        if not candidate:
            raise ValueError("device was not found in the current setup scan")
        if confirmed_model is not None:
            validated = unconfirmed_registration_candidate(candidate, confirmed_model)
            if validated is None:
                raise ValueError("現在の受信データでは指定した機種として登録できません。再受信して確認してください")
            return validated
        return candidate

    def register(self, request: dict[str, Any]) -> RegisteredSensor:
        candidate = self._registration_candidate(request["device_key"], request.get("confirmed_model"))
        if candidate.model == "omk_node":
            raise ValueError("OMK Nodeの登録とWi-Fi provisioningはまだ実装されていません")
        if candidate.model == "unknown_switchbot" or candidate.sensor_type == "unknown":
            raise ValueError("このSwitchBot機器は現在OMKで対応していないため登録できません")
        sensor = RegisteredSensor(
            device_key=candidate.device_key, sensor_id=request["sensor_id"], sensor_type=candidate.sensor_type,
            vendor=candidate.vendor, model=candidate.model, location=request.get("location", ""),
            display_name=request["display_name"], enabled=bool(request.get("enabled", True)),
        )
        with self._node_registration_lock, self._advertisement_lock:
            self._check_sensor_id(sensor.sensor_id)
            registered = self.registry.register(sensor)
        self._sync_ble_lists()
        if request.get("confirmed_model"):
            self.observations[candidate.device_key] = candidate
        # Remove it immediately; remaining candidates retain their order.
        self.setup_candidates.pop(candidate.device_key, None)
        self._setup_candidate_order.remove(candidate.device_key)
        return registered

    def suggested_sensor_id(self, device_key: str, confirmed_model: str | None = None) -> str:
        """Suggest a type-plus-sequence OMK ID without changing registration."""
        candidate = self._registration_candidate(device_key, confirmed_model)
        if candidate.model == "omk_node":
            raise ValueError("OMK Nodeの登録とWi-Fi provisioningはまだ実装されていません")
        if candidate.model == "unknown_switchbot" or candidate.sensor_type == "unknown":
            raise ValueError("このSwitchBot機器は現在OMKで対応しているセンサではありません")
        prefix = {
            "temperature_humidity_sensor": "th", "waterproof_sensor": "th", "co2_sensor": "co2",
            "motion_sensor": "motion", "presence_sensor": "motion", "contact_sensor": "contact", "plug_sensor": "plug",
        }.get(candidate.model, "sensor")
        with self._node_registration_lock:
            used_ids = self._node_logical_ids() | {sensor.sensor_id for sensor in self.registry.list()}
        index = 1
        while f"{prefix}-{index:03d}" in used_ids:
            index += 1
        return f"{prefix}-{index:03d}"

    def update_registered_sensor(self, device_key: str, request: dict[str, Any]) -> RegisteredSensor:
        """Update logical registry fields; observations remain keyed by device_key."""
        with self._node_registration_lock, self._advertisement_lock:
            self._check_sensor_id(request["sensor_id"], device_key)
            updated = self.registry.update(device_key, sensor_id=request["sensor_id"],
                display_name=request["display_name"], location=request["location"], enabled=bool(request["enabled"]))
        self._sync_ble_lists()
        return updated

    def delete_registered_sensor(self, device_key: str) -> RegisteredSensor:
        with self._node_registration_lock, self._advertisement_lock:
            removed = self.registry.delete(device_key)
            self._last_relay_state_observed.pop(device_key, None)
        self._sync_ble_lists()
        return removed

    def _stale_relay_state(self, observation: DecodedAdvertisement, observed: float) -> bool:
        if observation.sensor_type not in {"motion", "contact"}:
            return False
        key = observation.device_key
        last = self._last_relay_state_observed.get(key)
        if last is not None and observed < last:
            return True
        self._last_relay_state_observed[key] = observed
        return False

    def _publish_if_registered(self, advertisement: DecodedAdvertisement, sensor: RegisteredSensor | None, *,
                               source: str, relay_node_id: str | None, age_ms: int = 0,
                               received_mono: float | None = None) -> None:
        if sensor is None or not self._observation_is_valid(advertisement, sensor):
            return
        now = self._monotonic_provider() if received_mono is None else received_mono
        if source == "direct":
            # This is observation freshness, deliberately independent from
            # canonical rate limiting and whether a value changed.
            self._last_direct_observation_at[sensor.device_key] = now
            self._last_relay_state_observed.pop(sensor.device_key, None)
        elif source == "relay":
            last_direct = self._last_direct_observation_at.get(sensor.device_key)
            if last_direct is not None and now - last_direct < DIRECT_FRESHNESS_SECONDS:
                return
            if not sensor.enabled or self._stale_relay_state(advertisement, now - age_ms / 1000):
                return
            # Keep sensor health current even when the MQTT publish is rate-limited.
            self.observations[sensor.device_key] = advertisement
            if age_ms:
                measured = datetime.fromisoformat(advertisement.received_at) - timedelta(milliseconds=age_ms)
                advertisement = replace(advertisement, received_at=measured.isoformat(timespec="milliseconds"))
        else:
            return
        source_switched = self._last_canonical_source.get(sensor.device_key) not in (None, source)
        if sensor.sensor_type == "motion":
            self._publish_motion_change(sensor, advertisement, source, relay_node_id, source_switched)
            return
        if sensor.sensor_type == "contact":
            self._publish_contact_change(sensor, advertisement, source, relay_node_id, source_switched)
            return
        if sensor.sensor_type == "power":
            self._publish_power(sensor, advertisement, source, relay_node_id, source_switched)
            return
        if not sensor.enabled or not self._mqtt:
            return
        if sensor.sensor_type == "environment":
            published_at = self._last_environment_publish_at.get(sensor.device_key)
            now = self._monotonic_provider()
            if not source_switched and published_at is not None and now - published_at < ENVIRONMENT_PUBLISH_INTERVAL_SECONDS:
                return
        payload = {
            "device_id": sensor.sensor_id,
            "measured_at": advertisement.received_at,
            "quality": "normal",
            **advertisement.values,
        }
        payload["source"] = source
        if relay_node_id: payload["relay_node_id"] = relay_node_id
        self._mqtt.publish(f"omk/{sensor.sensor_id}/{sensor.sensor_type}", json.dumps(payload), qos=0, retain=False)
        self._last_canonical_source[sensor.device_key] = source
        if sensor.sensor_type == "environment":
            self._last_environment_publish_at[sensor.device_key] = now

    def _publish_power(self, sensor: RegisteredSensor, advertisement: DecodedAdvertisement, source: str,
                       relay_node_id: str | None, source_switched: bool) -> None:
        """Publish Plug power periodically, but switch transitions immediately."""
        switch_state = advertisement.values.get("switch_state")
        if switch_state not in (0, 1):
            return
        previous = self._previous_switch_state.get(sensor.device_key)
        self._previous_switch_state[sensor.device_key] = switch_state
        if not sensor.enabled or not self._mqtt:
            return
        now = self._monotonic_provider()
        last = self._last_power_publish_at.get(sensor.device_key)
        if not source_switched and previous == switch_state and last is not None and now - last < POWER_PUBLISH_INTERVAL_SECONDS:
            return
        payload = {"device_id": sensor.sensor_id, "measured_at": advertisement.received_at, "quality": "normal", **advertisement.values, "source": source}
        if relay_node_id: payload["relay_node_id"] = relay_node_id
        self._mqtt.publish(f"omk/{sensor.sensor_id}/power", json.dumps(payload), qos=0, retain=False)
        self._last_power_publish_at[sensor.device_key] = now
        self._last_canonical_source[sensor.device_key] = source

    def _publish_motion_change(self, sensor: RegisteredSensor, advertisement: DecodedAdvertisement, source: str,
                               relay_node_id: str | None, source_switched: bool) -> None:
        """Publish transitions immediately and the current state every 10 seconds."""
        state = advertisement.values.get("motion_state")
        if state not in (0, 1):
            return
        previous = self._previous_motion_state.get(sensor.device_key)
        self._previous_motion_state[sensor.device_key] = state
        self._publish_periodic_state(sensor, advertisement, state, previous, "motion_state", "motion", source, relay_node_id, source_switched)

    def _publish_contact_change(self, sensor: RegisteredSensor, advertisement: DecodedAdvertisement, source: str,
                                relay_node_id: str | None, source_switched: bool) -> None:
        """Publish transitions immediately and the current state every 10 seconds."""
        state = advertisement.values.get("contact_state")
        if state not in (0, 1):
            return
        previous = self._previous_contact_state.get(sensor.device_key)
        self._previous_contact_state[sensor.device_key] = state
        self._publish_periodic_state(sensor, advertisement, state, previous, "contact_state", "contact", source, relay_node_id, source_switched)

    def _publish_periodic_state(
        self,
        sensor: RegisteredSensor,
        advertisement: DecodedAdvertisement,
        state: int,
        previous: int | None,
        field: str,
        topic_kind: str,
        source: str,
        relay_node_id: str | None,
        source_switched: bool,
    ) -> None:
        if not sensor.enabled or not self._mqtt:
            return
        now = self._monotonic_provider()
        last = self._last_state_publish_at.get(sensor.device_key)
        if not source_switched and previous == state and last is not None and now - last < STATE_PUBLISH_INTERVAL_SECONDS:
            return
        payload = {
            "device_id": sensor.sensor_id,
            "measured_at": advertisement.received_at,
            **advertisement.values,
            "source": source,
        }
        if relay_node_id: payload["relay_node_id"] = relay_node_id
        self._mqtt.publish(f"omk/{sensor.sensor_id}/{topic_kind}", json.dumps(payload), qos=0, retain=False)
        self._last_state_publish_at[sensor.device_key] = now
        self._last_canonical_source[sensor.device_key] = source
