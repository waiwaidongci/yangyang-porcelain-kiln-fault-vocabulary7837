"""Dispatch actions with request deduplication and transaction-safe audit events."""
from collections.abc import Callable, Mapping
import json
import re
import sqlite3
import time

from .codec import encode, payload_hash
from .errors import ServiceError
from .storage import Storage

REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
Action = Callable[[sqlite3.Connection, dict], dict]

# Bounded in-process retries for a transient WAL lock.  The service already
# documents database_busy as retriable; absorbing a short retry window here
# keeps high-concurrency handover reads on one stable, already-published report.
BUSY_ATTEMPTS = 8
BUSY_BACKOFF_SECONDS = 0.01


def _busy(exc):
    return isinstance(exc, sqlite3.OperationalError) and \
        getattr(exc, "sqlite_errorname", "") in {"SQLITE_BUSY", "SQLITE_LOCKED"}


class Application:
    def __init__(self, path, configure, actions: Mapping[str, Action], replay_actions=None,
                 readonly_actions=None, snapshot_readers=None):
        self.storage = Storage(path, configure)
        self.actions = dict(actions)
        self.replay_actions = set(self.actions if replay_actions is None else replay_actions)
        self.readonly_actions = frozenset() if readonly_actions is None else frozenset(readonly_actions)
        self.snapshot_readers = dict(snapshot_readers or {})

    def _snapshot_once(self, snapshot, action, data, request_id, digest):
        with self.storage.connection() as db:
            with self.storage.transaction(db, readonly=True):
                replayed = False
                if request_id is not None:
                    previous = db.execute(
                        "SELECT action, digest FROM service_receipt WHERE request_id=?",
                        (request_id,),
                    ).fetchone()
                    if previous is not None:
                        if (previous["action"], previous["digest"]) != (action, digest):
                            raise ServiceError(409, "request_conflict",
                                               "Request identifier was used for different input")
                        replayed = True
                # A cached result can short-circuit only without an idempotency
                # key, or when that key's receipt already exists.  Otherwise the
                # write path must still record the receipt and audit event.
                if request_id is not None and not replayed:
                    return None, False
                return snapshot(db, data), replayed

    def _read_snapshot(self, snapshot, action, data, request_id, digest):
        for attempt in range(BUSY_ATTEMPTS):
            try:
                return self._snapshot_once(snapshot, action, data, request_id, digest)
            except sqlite3.OperationalError as exc:
                if not _busy(exc) or attempt == BUSY_ATTEMPTS - 1:
                    raise ServiceError(503, "database_busy",
                                       "State is busy. Retry the request.") from exc
                time.sleep(BUSY_BACKOFF_SECONDS * (attempt + 1))

    def dispatch(self, action, data, request_id=None):
        operation = self.actions.get(action)
        if operation is None:
            raise ServiceError(404, "unknown_action", f"No action named {action}")
        if request_id is not None and not REQUEST_ID.fullmatch(request_id):
            raise ServiceError(400, "invalid_request_id", "Use 1–128 identifier characters")
        if action not in self.replay_actions:
            request_id = None  # Recheck volatile state and permission changes.
        digest = payload_hash(data)

        # A reader that can be fully answered from an already-persisted result
        # runs on a deferred WAL snapshot and never takes the write lock, so
        # concurrent handover reads do not serialize against each other.  An
        # idempotent replay still surfaces its receipt flag on the same path.
        snapshot = self.snapshot_readers.get(action)
        if snapshot is not None:
            cached, replayed = self._read_snapshot(snapshot, action, data,
                                                   request_id, digest)
            if cached is not None:
                return cached, replayed

        readonly = action in self.readonly_actions
        for attempt in range(BUSY_ATTEMPTS):
            with self.storage.connection() as db:
                try:
                    with self.storage.transaction(db, readonly=readonly):
                        if request_id is not None:
                            previous = db.execute(
                                "SELECT action, digest, response FROM service_receipt WHERE request_id=?",
                                (request_id,),
                            ).fetchone()
                            if previous:
                                if (previous["action"], previous["digest"]) != (action, digest):
                                    raise ServiceError(409, "request_conflict", "Request identifier was used for different input")
                                return json.loads(previous["response"]), True
                        result = operation(db, data)
                        if not isinstance(result, dict):
                            raise TypeError(f"Action {action} returned a non-object result")
                        serialized = encode(result)
                        db.execute("INSERT INTO service_audit(action,digest) VALUES(?,?)",
                                   (action, digest))
                        if request_id is not None:
                            db.execute(
                                "INSERT INTO service_receipt(request_id,action,digest,response) VALUES(?,?,?,?)",
                                (request_id, action, digest, serialized),
                            )
                        return json.loads(serialized), False
                except (ValueError, KeyError, TypeError) as exc:
                    raise ServiceError(422, "invalid_action_input", str(exc)) from exc
                except sqlite3.IntegrityError as exc:
                    raise ServiceError(409, "state_conflict", "Input conflicts with stored state") from exc
                except sqlite3.OperationalError as exc:
                    if not _busy(exc) or attempt == BUSY_ATTEMPTS - 1:
                        if _busy(exc):
                            raise ServiceError(503, "database_busy",
                                               "State is busy. Retry the request.") from exc
                        raise
                    # Before waiting, give a competing publisher a chance: its
                    # committed result may now satisfy this read on the snapshot.
                    if snapshot is not None:
                        cached, replayed = self._read_snapshot(snapshot, action, data,
                                                               request_id, digest)
                        if cached is not None:
                            return cached, replayed
                    time.sleep(BUSY_BACKOFF_SECONDS * (attempt + 1))

    def recent_actions(self, limit=25):
        with self.storage.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT sequence, action, digest, created_at FROM service_audit "
                "ORDER BY sequence DESC LIMIT ?", (limit,),
            )]
