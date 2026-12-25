"""Reusable offline fake host and controllable clock for v1.2.0 host tests.

Designed for reuse across tickets #3, #5, #6, #9, #15, and #16 without real
API calls, wall-clock sleeping, or external dependencies.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

_BASE_EPOCH = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
_VALID_DELIVERY_MODES = frozenset({"event_driven", "group_only"})
_VALID_CANCELLATION_MODES = frozenset({"supported", "fail", "unsupported"})
_VALID_INHERITANCE_MODES = frozenset({
    "guaranteed_with_effort",
    "guaranteed_effort_unreported",
    "unavailable",
})


class ModelUnavailableError(RuntimeError):
    """Raised when spawning a model that is unavailable or disappeared."""

    def __init__(self, provider: str, model_id: str, detail: str = "") -> None:
        self.provider = provider
        self.model_id = model_id
        msg = f"Model unavailable: {provider}/{model_id}"
        if detail:
            msg = f"{msg} ({detail})"
        super().__init__(msg)


class SimulatedCrashError(RuntimeError):
    """Raised at an injected crash hook point for recovery testing."""

    def __init__(self, point: str) -> None:
        self.point = point
        super().__init__(f"Simulated crash at hook: {point}")


@dataclass(frozen=True)
class ScheduledCallback:
    """A timed callback registered on FakeClock."""

    callback_id: str
    fire_at: float
    seq: int
    payload: Any = None


@dataclass(frozen=True)
class HostEvent:
    """Observable event emitted by SimulatedHost."""

    seq: int
    event_type: str
    time: float
    attempt_id: str | None = None
    batch_id: str | None = None
    role: str | None = None
    model_key: tuple[str, str] | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    replayed: bool = False


class FakeClock:
    """Deterministic monotonic clock with schedulable callbacks."""

    def __init__(self, start: float = 0.0) -> None:
        if start < 0:
            raise ValueError(f"FakeClock start must be >= 0 (got {start})")
        self._now = float(start)
        self._seq = 0
        self._callbacks: dict[str, ScheduledCallback] = {}

    @property
    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError(f"Cannot rewind FakeClock by {seconds} seconds")
        self._now += float(seconds)
        return self._now

    def iso_now(self) -> str:
        return (_BASE_EPOCH + timedelta(seconds=self._now)).isoformat()

    def schedule_callback(
        self,
        delay: float,
        callback_id: str,
        payload: Any = None,
    ) -> ScheduledCallback:
        if delay < 0:
            raise ValueError(f"Callback delay must be >= 0 (got {delay})")
        self._seq += 1
        cb = ScheduledCallback(
            callback_id=callback_id,
            fire_at=self._now + float(delay),
            seq=self._seq,
            payload=copy.deepcopy(payload),
        )
        self._callbacks[callback_id] = cb
        return cb

    def cancel(self, callback_id: str) -> bool:
        return self._callbacks.pop(callback_id, None) is not None

    def pop_due(self) -> list[ScheduledCallback]:
        due = [cb for cb in self._callbacks.values() if cb.fire_at <= self._now]
        due.sort(key=lambda cb: (cb.fire_at, cb.seq))
        for cb in due:
            self._callbacks.pop(cb.callback_id, None)
        return due

    def pending_callbacks(self) -> list[ScheduledCallback]:
        return sorted(self._callbacks.values(), key=lambda cb: (cb.fire_at, cb.seq))


class SimulatedHost:
    """Controllable offline host simulator for dispatch, events, and failures."""

    def __init__(
        self,
        capabilities: dict[str, Any],
        *,
        clock: FakeClock | None = None,
    ) -> None:
        self.clock = clock if clock is not None else FakeClock()
        caps = copy.deepcopy(capabilities)

        delivery_mode = caps.get("delivery_mode", "event_driven")
        if delivery_mode not in _VALID_DELIVERY_MODES:
            raise ValueError(f"Unsupported delivery_mode: {delivery_mode!r}")
        cancellation_mode = caps.get("cancellation_mode", "supported")
        if cancellation_mode not in _VALID_CANCELLATION_MODES:
            raise ValueError(f"Unsupported cancellation_mode: {cancellation_mode!r}")
        inheritance = caps.get("session_inheritance", "guaranteed_with_effort")
        if inheritance not in _VALID_INHERITANCE_MODES:
            raise ValueError(f"Unsupported session_inheritance: {inheritance!r}")
        concurrency_cap = caps.get("concurrency_cap", 5)
        if not isinstance(concurrency_cap, int) or isinstance(concurrency_cap, bool) or concurrency_cap < 0:
            raise ValueError(f"concurrency_cap must be an integer >= 0 (got {concurrency_cap!r})")

        caps["delivery_mode"] = delivery_mode
        caps["cancellation_mode"] = cancellation_mode
        caps["session_inheritance"] = inheritance
        caps["concurrency_cap"] = concurrency_cap
        caps.setdefault("callbacks_enabled", True)
        caps.setdefault("shared_storage", True)
        caps.setdefault("strict_spending_cap_enforced", True)
        caps.setdefault("providers", [])
        self._base_capabilities = caps

        self._event_seq = 0
        self._events_by_seq: dict[int, HostEvent] = {}
        self._event_history: list[HostEvent] = []
        self._pending_queue: list[tuple[float, int, HostEvent]] = []
        self._group_buffers: dict[str, list[tuple[float, HostEvent]]] = {}

        self.dispatches: list[dict[str, Any]] = []
        self._attempts: dict[str, dict[str, Any]] = {}
        self._active_attempts: dict[str, dict[str, Any]] = {}
        self._idempotency_keys: set[str] = set()
        self._unavailable_models: set[tuple[str, str]] = {
            (str(entry["provider"]), str(entry["model_id"]))
            for entry in caps["providers"]
            if isinstance(entry, dict) and entry.get("available") is False
        }
        self._crash_hooks: dict[str, int] = {}
        self.peak_concurrency = 0
        self.group_history: list[dict[str, Any]] = []

    @property
    def active_count(self) -> int:
        return len(self._active_attempts)

    @property
    def active_attempt_ids(self) -> tuple[str, ...]:
        return tuple(self._active_attempts.keys())

    @property
    def event_history(self) -> list[HostEvent]:
        return list(self._event_history)

    def discover_capabilities(self) -> dict[str, Any]:
        """Return a fresh snapshot reflecting current model availability."""
        caps = copy.deepcopy(self._base_capabilities)
        for entry in caps.get("providers", []):
            key = (str(entry["provider"]), str(entry["model_id"]))
            entry["available"] = key not in self._unavailable_models
        return caps

    def set_model_available(self, provider: str, model_id: str, available: bool) -> None:
        key = (provider, model_id)
        if available:
            self._unavailable_models.discard(key)
        else:
            self._unavailable_models.add(key)
            self._enqueue_event(
                "model_unavailable",
                model_key=key,
                payload={"provider": provider, "model_id": model_id},
                delay=0.0,
            )

    def _next_seq(self) -> int:
        self._event_seq += 1
        return self._event_seq

    def _enqueue_event(
        self,
        event_type: str,
        *,
        attempt_id: str | None = None,
        batch_id: str | None = None,
        role: str | None = None,
        model_key: tuple[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        delay: float = 0.0,
        replayed: bool = False,
        group_id: str | None = None,
    ) -> HostEvent:
        if delay < 0:
            raise ValueError(f"Event delay must be >= 0 (got {delay})")
        seq = self._next_seq()
        deliver_at = self.clock.now + float(delay)
        event_payload = copy.deepcopy(payload) if payload is not None else {}
        if group_id is not None:
            event_payload["group_id"] = group_id
        event = HostEvent(
            seq=seq,
            event_type=event_type,
            time=deliver_at,
            attempt_id=attempt_id,
            batch_id=batch_id,
            role=role,
            model_key=model_key,
            payload=event_payload,
            replayed=replayed,
        )
        self._events_by_seq[seq] = event
        self._event_history.append(event)
        if group_id is not None and self._base_capabilities["delivery_mode"] == "group_only":
            self._group_buffers.setdefault(group_id, []).append((deliver_at, event))
        else:
            self._pending_queue.append((deliver_at, seq, event))
        return event

    def _find_catalog_entry(self, provider: str, model_id: str) -> dict[str, Any] | None:
        for entry in self._base_capabilities.get("providers", []):
            if entry.get("provider") == provider and entry.get("model_id") == model_id:
                return entry
        return None

    def spawn(
        self,
        attempt_id: str,
        *,
        role: str,
        provider: str,
        model_id: str,
        effort: str | None = None,
        batch_id: str | None = None,
        idempotency_key: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Spawn a simulated delegated worker enforcing cap, idempotency, and availability."""
        if attempt_id in self._attempts:
            raise ValueError(f"Duplicate attempt_id: {attempt_id!r}")
        if idempotency_key is not None and idempotency_key in self._idempotency_keys:
            raise ValueError(f"Duplicate idempotency_key: {idempotency_key!r}")

        cap = self._base_capabilities["concurrency_cap"]
        if cap == 0:
            raise RuntimeError("Host supports 0 concurrent delegated children")
        if len(self._active_attempts) >= cap:
            raise RuntimeError(
                f"Concurrency cap {cap} exceeded (active={len(self._active_attempts)})"
            )

        catalog_entry = self._find_catalog_entry(provider, model_id)
        if catalog_entry is None:
            raise ModelUnavailableError(provider, model_id, "not in host catalog")
        if (provider, model_id) in self._unavailable_models:
            raise ModelUnavailableError(provider, model_id, "marked unavailable")

        supported_efforts = catalog_entry.get("supported_efforts") or []
        if effort is not None and supported_efforts and effort not in supported_efforts:
            raise ValueError(
                f"Unsupported effort {effort!r} for {provider}/{model_id} "
                f"(supported: {list(supported_efforts)})"
            )

        self.maybe_crash("after_claim")

        record: dict[str, Any] = {
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
            "idempotency_key": idempotency_key,
            "started_at": self.clock.now,
            "finished_at": None,
            "status": "active",
            "payload": copy.deepcopy(payload) if payload is not None else {},
        }
        self._attempts[attempt_id] = record
        self._active_attempts[attempt_id] = record
        self.dispatches.append(record)
        if idempotency_key is not None:
            self._idempotency_keys.add(idempotency_key)
        if len(self._active_attempts) > self.peak_concurrency:
            self.peak_concurrency = len(self._active_attempts)

        self._enqueue_event(
            "spawned",
            attempt_id=attempt_id,
            batch_id=batch_id,
            role=role,
            model_key=(provider, model_id),
            payload={"effort": effort},
            delay=0.0,
        )
        self.maybe_crash("after_launch")
        return copy.deepcopy(record)

    def emit_chunk(
        self,
        attempt_id: str,
        chunk: dict[str, Any],
        *,
        delay: float = 0.0,
    ) -> HostEvent:
        record = self._attempts[attempt_id]
        return self._enqueue_event(
            "chunk",
            attempt_id=attempt_id,
            batch_id=record["batch_id"],
            role=record["role"],
            model_key=(record["provider"], record["model_id"]),
            payload={"chunk": copy.deepcopy(chunk)},
            delay=delay,
        )

    def complete(
        self,
        attempt_id: str,
        result: dict[str, Any] | None = None,
        *,
        delay: float = 0.0,
        group_id: str | None = None,
    ) -> HostEvent:
        record = self._attempts[attempt_id]
        return self._enqueue_event(
            "completed",
            attempt_id=attempt_id,
            batch_id=record["batch_id"],
            role=record["role"],
            model_key=(record["provider"], record["model_id"]),
            payload={"result": copy.deepcopy(result) if result is not None else {}},
            delay=delay,
            group_id=group_id,
        )

    def fail(
        self,
        attempt_id: str,
        reason: str = "",
        *,
        delay: float = 0.0,
        group_id: str | None = None,
    ) -> HostEvent:
        record = self._attempts[attempt_id]
        return self._enqueue_event(
            "failed",
            attempt_id=attempt_id,
            batch_id=record["batch_id"],
            role=record["role"],
            model_key=(record["provider"], record["model_id"]),
            payload={"reason": reason},
            delay=delay,
            group_id=group_id,
        )

    def cancel(self, attempt_id: str) -> dict[str, Any]:
        record = self._attempts[attempt_id]
        mode = self._base_capabilities["cancellation_mode"]
        if mode == "unsupported":
            self._enqueue_event(
                "cancel_unsupported",
                attempt_id=attempt_id,
                batch_id=record["batch_id"],
                role=record["role"],
                model_key=(record["provider"], record["model_id"]),
                delay=0.0,
            )
            return {"ok": False, "status": "unsupported", "confirmed": False}
        if mode == "fail":
            self._enqueue_event(
                "cancel_failed",
                attempt_id=attempt_id,
                batch_id=record["batch_id"],
                role=record["role"],
                model_key=(record["provider"], record["model_id"]),
                delay=0.0,
            )
            return {"ok": False, "status": "cancel_failed", "confirmed": False}

        # mode == "supported"
        record["status"] = "cancelled"
        record["finished_at"] = self.clock.now
        self._active_attempts.pop(attempt_id, None)
        self._enqueue_event(
            "cancelled",
            attempt_id=attempt_id,
            batch_id=record["batch_id"],
            role=record["role"],
            model_key=(record["provider"], record["model_id"]),
            delay=0.0,
        )
        return {"ok": True, "status": "cancelled", "confirmed": True}

    def release_confirmed(self, attempt_id: str, *, status: str = "terminated") -> None:
        """Confirm host termination of a previously unconfirmed attempt."""
        if attempt_id in self._attempts:
            self._attempts[attempt_id]["status"] = status
            self._attempts[attempt_id]["finished_at"] = self.clock.now
        self._active_attempts.pop(attempt_id, None)

    def flush_group(self, group_id: str) -> list[HostEvent]:
        """Release buffered events for a group_only host batch wave."""
        buffered = self._group_buffers.pop(group_id, [])
        flushed: list[HostEvent] = []
        for deliver_at, event in buffered:
            self._pending_queue.append((max(deliver_at, self.clock.now), event.seq, event))
            flushed.append(event)
        if flushed:
            self.group_history.append({
                "group_id": group_id,
                "flushed_at": self.clock.now,
                "attempt_ids": [ev.attempt_id for ev in flushed],
            })
        return flushed

    def replay_event(self, seq: int) -> HostEvent:
        """Replay a prior event by sequence number to verify idempotency."""
        orig = self._events_by_seq[seq]
        return self._enqueue_event(
            orig.event_type,
            attempt_id=orig.attempt_id,
            batch_id=orig.batch_id,
            role=orig.role,
            model_key=orig.model_key,
            payload=orig.payload,
            delay=0.0,
            replayed=True,
        )

    def schedule_event(
        self,
        event_type: str,
        *,
        attempt_id: str | None = None,
        batch_id: str | None = None,
        role: str | None = None,
        payload: dict[str, Any] | None = None,
        delay: float = 0.0,
    ) -> HostEvent:
        return self._enqueue_event(
            event_type,
            attempt_id=attempt_id,
            batch_id=batch_id,
            role=role,
            payload=payload,
            delay=delay,
        )

    def poll_events(self) -> list[HostEvent]:
        """Drain all due events in delivery order and release terminal slots."""
        due = [item for item in self._pending_queue if item[0] <= self.clock.now]
        remaining = [item for item in self._pending_queue if item[0] > self.clock.now]
        due.sort(key=lambda item: (item[0], item[1]))
        self._pending_queue = remaining

        delivered: list[HostEvent] = []
        for _, _, event in due:
            if not event.replayed and event.attempt_id and event.event_type in {"completed", "failed", "cancelled"}:
                record = self._attempts.get(event.attempt_id)
                if record is not None and record["status"] == "active":
                    record["status"] = event.event_type
                    record["finished_at"] = event.time
                self._active_attempts.pop(event.attempt_id, None)
            delivered.append(event)
        return delivered

    def schedule_callback(self, delay: float, callback_id: str, payload: Any = None) -> bool:
        if not self._base_capabilities["callbacks_enabled"]:
            return False
        self.clock.schedule_callback(delay, callback_id, payload)
        return True

    def poll_callbacks(self) -> list[ScheduledCallback]:
        if not self._base_capabilities["callbacks_enabled"]:
            return []
        return self.clock.pop_due()

    def inject_crash(self, point: str, *, count: int = 1) -> None:
        if count < 0:
            raise ValueError(f"crash count must be >= 0 (got {count})")
        self._crash_hooks[point] = count

    def maybe_crash(self, point: str) -> None:
        remaining = self._crash_hooks.get(point, 0)
        if remaining > 0:
            self._crash_hooks[point] = remaining - 1
            raise SimulatedCrashError(point)

    def snapshot(self) -> dict[str, Any]:
        return {
            "now": self.clock.now,
            "active_count": self.active_count,
            "active_attempt_ids": list(self.active_attempt_ids),
            "peak_concurrency": self.peak_concurrency,
            "dispatch_count": len(self.dispatches),
            "dispatches": copy.deepcopy(self.dispatches),
            "unavailable_models": sorted(self._unavailable_models),
            "delivery_mode": self._base_capabilities["delivery_mode"],
            "cancellation_mode": self._base_capabilities["cancellation_mode"],
            "callbacks_enabled": self._base_capabilities["callbacks_enabled"],
            "group_history": copy.deepcopy(self.group_history),
        }
