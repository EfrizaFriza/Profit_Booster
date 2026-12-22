"""
Pluggable Persistence Layer (`StorageAdapter` Protocol) with Per-User Isolation.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, TypeVar

from app.config import (
    AUDIT_LOG_PATH,
    PORTFOLIO_PATH,
    PROPOSALS_PATH,
    RUNTIME_DATA_DIR,
    SCENARIOS_FIXTURE_PATH,
    TRACES_PATH,
    UMKM_PROFILE_PATH,
    StorageMode,
    get_runtime_settings,
)
from app.models import (
    AgentTraceEvent,
    AuditLogEntry,
    ExecutionProposal,
    Portfolio,
    ProposalStatus,
    UMKMProfile,
)

T = TypeVar("T")

_GLOBAL_STORAGE_LOCK = threading.RLock()
_SAFE_UID_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _sanitize_uid(user_id: str) -> str:
    cleaned = _SAFE_UID_RE.sub("_", (user_id or "").strip())[:128]
    return cleaned or "default"


class StorageAdapter(Protocol):
    def for_user(self, user_id: str) -> "StorageAdapter": ...
    def load_umkm_profile(self) -> UMKMProfile: ...
    def save_umkm_profile(self, profile: UMKMProfile) -> None: ...
    def load_portfolio(self) -> Portfolio: ...
    def save_portfolio(self, portfolio: Portfolio) -> None: ...
    def save_proposal(self, proposal: ExecutionProposal) -> None: ...
    def supersede_pending_proposals(self, reason: str = "Superseded by scenario switch") -> int: ...
    def get_proposal(self, proposal_id: str) -> Optional[ExecutionProposal]: ...
    def list_proposals(self, limit: int = 25) -> list[ExecutionProposal]: ...
    def mutate_proposal_atomic(
        self,
        proposal_id: str,
        mutator: Callable[[ExecutionProposal], tuple[ExecutionProposal, T]],
    ) -> tuple[ExecutionProposal, T]: ...
    def append_audit_log(self, entry: AuditLogEntry) -> None: ...
    def list_audit_logs(self, limit: int = 100) -> list[AuditLogEntry]: ...
    def append_trace_event(self, event: AgentTraceEvent) -> None: ...
    def get_trace_events(self, run_id: str) -> list[AgentTraceEvent]: ...
    def get_latest_run_id(self) -> Optional[str]: ...
    def is_profile_initialized(self) -> bool: ...
    def reset_workspace(self) -> None: ...


def _read_json(path: Path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def _write_json_atomic(path: Path, payload: Any, keep_backup: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if keep_backup and path.exists():
        try:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except OSError:
            pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class JsonStorageAdapter:
    """Thread-safe atomic JSON storage adapter with per-user subdirectory isolation."""

    def __init__(self, base_dir: Path = RUNTIME_DATA_DIR, user_id: str = "default"):
        self.root_dir = Path(base_dir)
        self.user_id = _sanitize_uid(user_id)
        self.base_dir = self.root_dir if self.user_id == "default" else (self.root_dir / "users" / self.user_id)
        self.umkm_path = self.base_dir / UMKM_PROFILE_PATH.name
        self.portfolio_path = self.base_dir / PORTFOLIO_PATH.name
        self.proposals_path = self.base_dir / PROPOSALS_PATH.name
        self.audit_path = self.base_dir / AUDIT_LOG_PATH.name
        self.traces_path = self.base_dir / TRACES_PATH.name
        self._lock = _GLOBAL_STORAGE_LOCK

    def for_user(self, user_id: str) -> "JsonStorageAdapter":
        uid = _sanitize_uid(user_id)
        if uid == self.user_id:
            return self
        return JsonStorageAdapter(base_dir=self.root_dir, user_id=uid)

    def _default_fixture_scenario(self) -> dict[str, Any]:
        raw = _read_json(SCENARIOS_FIXTURE_PATH, {})
        scenarios = raw.get("scenarios", [])
        if scenarios:
            return scenarios[0]
        raise RuntimeError(f"Synthetic scenarios fixture missing at {SCENARIOS_FIXTURE_PATH}")

    def load_umkm_profile(self) -> UMKMProfile:
        with self._lock:
            raw = _read_json(self.umkm_path, None)
            if raw is None:
                sc = self._default_fixture_scenario()
                prof = UMKMProfile.model_validate(sc["umkm_profile"])
                _write_json_atomic(self.umkm_path, prof.model_dump(mode="json"))
                return prof
            return UMKMProfile.model_validate(raw)

    def save_umkm_profile(self, profile: UMKMProfile) -> None:
        with self._lock:
            _write_json_atomic(self.umkm_path, profile.model_dump(mode="json"))

    def load_portfolio(self) -> Portfolio:
        with self._lock:
            raw = _read_json(self.portfolio_path, None)
            if raw is None:
                if self.user_id != "default":
                    return Portfolio(cash_usd=0.0, cash_idr=0.0, holdings={}, trade_history=[])
                sc = self._default_fixture_scenario()
                port = Portfolio.model_validate(sc["portfolio"])
                _write_json_atomic(self.portfolio_path, port.model_dump(mode="json", exclude_none=True))
                return port
            return Portfolio.model_validate(raw)

    def save_portfolio(self, portfolio: Portfolio) -> None:
        with self._lock:
            _write_json_atomic(self.portfolio_path, portfolio.model_dump(mode="json", exclude_none=True))

    def _load_all_proposals_unlocked(self) -> dict[str, dict[str, Any]]:
        data = _read_json(self.proposals_path, {})
        return data if isinstance(data, dict) else {}

    def save_proposal(self, proposal: ExecutionProposal) -> None:
        with self._lock:
            store = self._load_all_proposals_unlocked()
            if proposal.status == ProposalStatus.PENDING_APPROVAL:
                for pid, raw in list(store.items()):
                    if pid != proposal.proposal_id and raw.get("status") == ProposalStatus.PENDING_APPROVAL.value:
                        raw["status"] = ProposalStatus.SUPERSEDED.value
                        raw["decision_note"] = f"Superseded by newer proposal {proposal.proposal_id}"
            store[proposal.proposal_id] = proposal.model_dump(mode="json")
            _write_json_atomic(self.proposals_path, store)

    def supersede_pending_proposals(self, reason: str = "Superseded by scenario switch") -> int:
        with self._lock:
            store = self._load_all_proposals_unlocked()
            count = 0
            for raw in store.values():
                if raw.get("status") == ProposalStatus.PENDING_APPROVAL.value:
                    raw["status"] = ProposalStatus.SUPERSEDED.value
                    raw["decision_note"] = reason
                    count += 1
            if count:
                _write_json_atomic(self.proposals_path, store)
            return count

    def get_proposal(self, proposal_id: str) -> Optional[ExecutionProposal]:
        with self._lock:
            store = self._load_all_proposals_unlocked()
            raw = store.get(proposal_id)
            return ExecutionProposal.model_validate(raw) if raw else None

    def list_proposals(self, limit: int = 25) -> list[ExecutionProposal]:
        with self._lock:
            store = self._load_all_proposals_unlocked()
            items = [ExecutionProposal.model_validate(v) for v in store.values()]
            items.sort(key=lambda p: p.created_at, reverse=True)
            return items[:limit]

    def mutate_proposal_atomic(
        self,
        proposal_id: str,
        mutator: Callable[[ExecutionProposal], tuple[ExecutionProposal, T]],
    ) -> tuple[ExecutionProposal, T]:
        with self._lock:
            store = self._load_all_proposals_unlocked()
            raw = store.get(proposal_id)
            if raw is None:
                raise KeyError(f"Proposal '{proposal_id}' not found")
            current = ExecutionProposal.model_validate(raw)
            updated, result = mutator(current)
            store[proposal_id] = updated.model_dump(mode="json")
            _write_json_atomic(self.proposals_path, store)
            return updated, result

    def append_audit_log(self, entry: AuditLogEntry) -> None:
        with self._lock:
            logs = _read_json(self.audit_path, [])
            if not isinstance(logs, list):
                logs = []
            logs.append(entry.model_dump(mode="json"))
            _write_json_atomic(self.audit_path, logs, keep_backup=False)

    def list_audit_logs(self, limit: int = 100) -> list[AuditLogEntry]:
        with self._lock:
            logs = _read_json(self.audit_path, [])
            if not isinstance(logs, list):
                return []
            parsed = [AuditLogEntry.model_validate(item) for item in logs]
            parsed.sort(key=lambda e: e.timestamp, reverse=True)
            return parsed[:limit]

    def append_trace_event(self, event: AgentTraceEvent) -> None:
        with self._lock:
            traces = _read_json(self.traces_path, {"runs": {}, "latest_run_id": None})
            if not isinstance(traces, dict) or "runs" not in traces:
                traces = {"runs": {}, "latest_run_id": None}
            run_list = traces["runs"].setdefault(event.run_id, [])
            run_list.append(event.model_dump(mode="json"))
            traces["latest_run_id"] = event.run_id
            _write_json_atomic(self.traces_path, traces, keep_backup=False)

    def get_trace_events(self, run_id: str) -> list[AgentTraceEvent]:
        with self._lock:
            traces = _read_json(self.traces_path, {"runs": {}})
            raw_list = traces.get("runs", {}).get(run_id, [])
            events = [AgentTraceEvent.model_validate(e) for e in raw_list]
            events.sort(key=lambda e: e.seq)
            return events

    def get_latest_run_id(self) -> Optional[str]:
        with self._lock:
            traces = _read_json(self.traces_path, {})
            return traces.get("latest_run_id")
    
    def is_profile_initialized(self) -> bool:
        if self.user_id == "default":
            return True
        with self._lock:
            return self.umkm_path.exists()
        
    def reset_workspace(self) -> None:
        with self._lock:
            for p in (self.umkm_path, self.portfolio_path, self.proposals_path, self.audit_path, self.traces_path):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass



class FirestoreStorageAdapter:
    """
    Production Google Cloud Firestore adapter scoping all state under
    `{prefix}_users/{uid}/{collection}` with atomic Firestore transactions.
    """

    def __init__(
        self,
        project_id: Optional[str] = None,
        collection_prefix: Optional[str] = None,
        user_id: str = "default",
        db_client: Any = None,
    ):
        self.project_id = project_id or os.getenv("GOOGLE_CLOUD_PROJECT") or ""
        self.prefix = collection_prefix or os.getenv("FIRESTORE_COLLECTION_PREFIX", "treasury_copilot")
        self.user_id = _sanitize_uid(user_id)
        if not self.project_id and db_client is None:
            raise RuntimeError(
                "STORAGE_MODE=FIRESTORE requires GOOGLE_CLOUD_PROJECT and Application Default Credentials. "
                "Set STORAGE_MODE=JSON in .env for offline/zero-key local operation."
            )
        try:
            from google.cloud import firestore  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "google-cloud-firestore package is not installed. Install it before enabling STORAGE_MODE=FIRESTORE."
            ) from exc
        self._firestore = firestore
        self._db = db_client if db_client is not None else firestore.Client(project=self.project_id)

    def for_user(self, user_id: str) -> "FirestoreStorageAdapter":
        uid = _sanitize_uid(user_id)
        if uid == self.user_id:
            return self
        return FirestoreStorageAdapter(
            project_id=self.project_id,
            collection_prefix=self.prefix,
            user_id=uid,
            db_client=self._db,
        )

    def _col(self, suffix: str):
        return (
            self._db.collection(f"{self.prefix}_users")
            .document(self.user_id)
            .collection(suffix)
        )

    def load_umkm_profile(self) -> UMKMProfile:
        doc = self._col("profiles").document("active").get()
        if not doc.exists:
            sc = _read_json(SCENARIOS_FIXTURE_PATH, {})["scenarios"][0]
            prof = UMKMProfile.model_validate(sc["umkm_profile"])
            self.save_umkm_profile(prof)
            return prof
        return UMKMProfile.model_validate(doc.to_dict())

    def save_umkm_profile(self, profile: UMKMProfile) -> None:
        self._col("profiles").document("active").set(profile.model_dump(mode="json"))

    def load_portfolio(self) -> Portfolio:
        doc = self._col("portfolios").document("active").get()
        if not doc.exists:
            if self.user_id != "default":
                return Portfolio(cash_usd=0.0, cash_idr=0.0, holdings={}, trade_history=[])
            sc = _read_json(SCENARIOS_FIXTURE_PATH, {})["scenarios"][0]
            port = Portfolio.model_validate(sc["portfolio"])
            self.save_portfolio(port)
            return port
        return Portfolio.model_validate(doc.to_dict())

    def save_portfolio(self, portfolio: Portfolio) -> None:
        self._col("portfolios").document("active").set(portfolio.model_dump(mode="json", exclude_none=True))

    def supersede_pending_proposals(
        self,
        reason: str = "Superseded by scenario switch",
        exclude_id: Optional[str] = None,
    ) -> int:
        docs = self._col("proposals").where("status", "==", ProposalStatus.PENDING_APPROVAL.value).stream()
        count = 0
        for doc in docs:
            if exclude_id and doc.id == exclude_id:
                continue
            doc.reference.update({"status": ProposalStatus.SUPERSEDED.value, "decision_note": reason})
            count += 1
        return count

    def save_proposal(self, proposal: ExecutionProposal) -> None:
        if proposal.status == ProposalStatus.PENDING_APPROVAL:
            self.supersede_pending_proposals(
                f"Superseded by newer proposal {proposal.proposal_id}",
                exclude_id=proposal.proposal_id,
            )
        self._col("proposals").document(proposal.proposal_id).set(proposal.model_dump(mode="json"))

    def get_proposal(self, proposal_id: str) -> Optional[ExecutionProposal]:
        doc = self._col("proposals").document(proposal_id).get()
        return ExecutionProposal.model_validate(doc.to_dict()) if doc.exists else None

    def list_proposals(self, limit: int = 25) -> list[ExecutionProposal]:
        docs = (
            self._col("proposals")
            .order_by("created_at", direction=self._firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        return [ExecutionProposal.model_validate(d.to_dict()) for d in docs]

    def mutate_proposal_atomic(
        self,
        proposal_id: str,
        mutator: Callable[[ExecutionProposal], tuple[ExecutionProposal, T]],
    ) -> tuple[ExecutionProposal, T]:
        doc_ref = self._col("proposals").document(proposal_id)
        transaction = self._db.transaction()
        holder: dict[str, Any] = {}

        @self._firestore.transactional
        def _txn(txn):
            snap = doc_ref.get(transaction=txn)
            if not snap.exists:
                raise KeyError(f"Proposal '{proposal_id}' not found in Firestore")
            current = ExecutionProposal.model_validate(snap.to_dict())
            updated, res = mutator(current)
            txn.set(doc_ref, updated.model_dump(mode="json"))
            holder["updated"] = updated
            holder["result"] = res

        _txn(transaction)
        return holder["updated"], holder["result"]

    def append_audit_log(self, entry: AuditLogEntry) -> None:
        self._col("audit_log").document(entry.audit_id).set(entry.model_dump(mode="json"))

    def list_audit_logs(self, limit: int = 100) -> list[AuditLogEntry]:
        docs = (
            self._col("audit_log")
            .order_by("timestamp", direction=self._firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        return [AuditLogEntry.model_validate(d.to_dict()) for d in docs]

    def append_trace_event(self, event: AgentTraceEvent) -> None:
        self._col("traces").document(f"{event.run_id}_{event.seq:04d}").set(event.model_dump(mode="json"))
        self._col("meta").document("latest_run").set({"latest_run_id": event.run_id})

    def get_trace_events(self, run_id: str) -> list[AgentTraceEvent]:
        docs = self._col("traces").where("run_id", "==", run_id).stream()
        events = [AgentTraceEvent.model_validate(d.to_dict()) for d in docs]
        events.sort(key=lambda e: e.seq)
        return events

    def get_latest_run_id(self) -> Optional[str]:
        doc = self._col("meta").document("latest_run").get()
        return doc.to_dict().get("latest_run_id") if doc.exists else None

    def is_profile_initialized(self) -> bool:
        if self.user_id == "default":
            return True
        return bool(self._col("profiles").document("active").get().exists)

    def reset_workspace(self) -> None:
        self._col("profiles").document("active").delete()
        self._col("portfolios").document("active").delete()
        self.supersede_pending_proposals("Cleared by user workspace reset")
        self._col("meta").document("latest_run").delete()


def build_storage_adapter(base_dir: Path = RUNTIME_DATA_DIR) -> StorageAdapter:
    cfg = get_runtime_settings()
    if cfg.storage_mode is StorageMode.FIRESTORE:
        return FirestoreStorageAdapter()
    return JsonStorageAdapter(base_dir=base_dir)
