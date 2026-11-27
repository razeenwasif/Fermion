"""Local SQLite persistence for Direct Mode UI state (notifications + model registry)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

KEEP_NOTIFICATIONS_MS = 30 * 24 * 3600 * 1000

NEXT_STAGES: dict[str, list[str]] = {
    "candidate": ["staging", "archived"],
    "staging": ["production", "archived"],
    "production": ["archived"],
    "archived": ["candidate"],
}


class LocalUIStore:
    """SQLite-backed store for notifications and the model registry in Zero-Firebase Direct Mode."""

    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        self.version = 0
        self.on_change: Callable[[], None] | None = None
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                level TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                job_id TEXT,
                sweep_id TEXT,
                node TEXT,
                read INTEGER NOT NULL DEFAULT 0,
                created_ms INTEGER NOT NULL
            )""")
            self.db.execute("CREATE INDEX IF NOT EXISTS notifications_created ON notifications(created_ms DESC)")
            self.db.execute("""CREATE TABLE IF NOT EXISTS models (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                owner_uid TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                version_count INTEGER NOT NULL DEFAULT 0,
                latest_version INTEGER NOT NULL DEFAULT 0,
                production_version_id TEXT,
                tags TEXT NOT NULL DEFAULT '[]'
            )""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS model_versions (
                id TEXT PRIMARY KEY,
                model_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                owner_uid TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                run_id TEXT NOT NULL,
                pod_id TEXT NOT NULL,
                weights_path TEXT,
                weights_url TEXT,
                artifact TEXT,
                perf_metrics TEXT NOT NULL DEFAULT '{}',
                stage TEXT NOT NULL DEFAULT 'candidate',
                promoted_at INTEGER,
                promoted_by_uid TEXT,
                notes TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]'
            )""")
            self.db.execute("CREATE INDEX IF NOT EXISTS model_versions_model ON model_versions(model_id, version DESC)")

    def _bump(self) -> None:
        self.version += 1
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    # ── notifications ──────────────────────────────────────────────────────
    @staticmethod
    def _notice_row(row: tuple) -> dict[str, Any]:
        nid, kind, level, title, body, job_id, sweep_id, node, read, created_ms = row
        return {
            "id": nid,
            "kind": kind,
            "level": level,
            "title": title,
            "body": body,
            "job_id": job_id,
            "sweep_id": sweep_id,
            "node": node,
            "read": bool(read),
            "created_at": created_ms,
        }

    def add_notification(self, note: dict[str, Any]) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        nid = f"n-{uuid.uuid4().hex[:8]}"
        row = (
            nid,
            str(note.get("kind") or "info"),
            str(note.get("level") or "info"),
            str(note.get("title") or ""),
            str(note.get("body") or ""),
            note.get("job_id"),
            note.get("sweep_id"),
            note.get("node"),
            0,
            now_ms,
        )
        cutoff = now_ms - KEEP_NOTIFICATIONS_MS
        with self.lock, self.db:
            self.db.execute("INSERT INTO notifications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
            self.db.execute("DELETE FROM notifications WHERE created_ms < ?", (cutoff,))
        self._bump()
        return self._notice_row(row)

    def list_notifications(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id, kind, level, title, body, job_id, sweep_id, node, read, created_ms "
                "FROM notifications ORDER BY created_ms DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._notice_row(r) for r in rows]

    def mark_read(self, notice_id: str) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("UPDATE notifications SET read = 1 WHERE id = ?", (notice_id,))
            changed = cur.rowcount > 0
        if changed:
            self._bump()
        return changed

    def mark_all_read(self) -> int:
        with self.lock, self.db:
            cur = self.db.execute("UPDATE notifications SET read = 1 WHERE read = 0")
            n = cur.rowcount
        if n:
            self._bump()
        return n

    def clear_notifications(self) -> int:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM notifications")
            n = cur.rowcount
        if n:
            self._bump()
        return n

    # ── model registry ─────────────────────────────────────────────────────
    @staticmethod
    def _model_row(row: tuple) -> dict[str, Any]:
        mid, name, desc, owner_uid, created_at, version_count, latest_version, prod_id, tags = row
        return {
            "id": mid,
            "name": name,
            "description": desc,
            "owner_uid": owner_uid,
            "created_at": created_at,
            "version_count": version_count,
            "latest_version": latest_version,
            "production_version_id": prod_id,
            "tags": json.loads(tags or "[]"),
        }

    @staticmethod
    def _version_row(row: tuple) -> dict[str, Any]:
        (vid, model_id, version, owner_uid, created_at, run_id, pod_id, weights_path,
         weights_url, artifact, perf_metrics, stage, promoted_at, promoted_by_uid, notes, tags) = row
        return {
            "id": vid,
            "model_id": model_id,
            "version": version,
            "owner_uid": owner_uid,
            "created_at": created_at,
            "run_id": run_id,
            "pod_id": pod_id,
            "weights_path": weights_path,
            "weights_url": weights_url,
            "artifact": json.loads(artifact) if artifact else None,
            "perf_metrics": json.loads(perf_metrics or "{}"),
            "stage": stage,
            "promoted_at": promoted_at,
            "promoted_by_uid": promoted_by_uid,
            "notes": notes,
            "tags": json.loads(tags or "[]"),
        }

    def list_models(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id, name, description, owner_uid, created_at, version_count, latest_version, "
                "production_version_id, tags FROM models ORDER BY created_at DESC"
            ).fetchall()
        return [self._model_row(r) for r in rows]

    def list_model_versions(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id, model_id, version, owner_uid, created_at, run_id, pod_id, weights_path, "
                "weights_url, artifact, perf_metrics, stage, promoted_at, promoted_by_uid, notes, tags "
                "FROM model_versions ORDER BY version DESC"
            ).fetchall()
        return [self._version_row(r) for r in rows]

    def register_version(self, payload: dict[str, Any]) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        owner_uid = str(payload.get("owner_uid") or "local")
        model_id = payload.get("model_id")
        new_name = str(payload.get("new_model_name") or "").strip()
        if not model_id and not new_name:
            raise ValueError("Model name is required.")

        artifact = payload.get("artifact")
        weights_path = payload.get("weights_path")
        if weights_path is None and isinstance(artifact, dict) and artifact.get("name"):
            node = artifact.get("node") or payload.get("pod_id") or ""
            weights_path = f"{node}:{artifact['name']}:v{artifact.get('version', 0)}"

        summary = payload.get("summary")
        if not isinstance(summary, dict):
            summary = {}
        clean_summary = {
            str(k): float(v) for k, v in summary.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and not str(k).startswith("system/")
        }
        notes = str(payload.get("notes") or "")
        tags = [str(t) for t in (payload.get("tags") or [])]
        vid = f"mv-{uuid.uuid4().hex[:10]}"

        with self.lock, self.db:
            if not model_id:
                model_id = f"m-{uuid.uuid4().hex[:10]}"
                version_num = 1
                self.db.execute(
                    "INSERT INTO models VALUES (?, ?, '', ?, ?, 1, 1, NULL, '[]')",
                    (model_id, new_name, owner_uid, now_ms),
                )
            else:
                row = self.db.execute(
                    "SELECT version_count, latest_version FROM models WHERE id = ?", (str(model_id),)
                ).fetchone()
                if row is None:
                    raise KeyError(str(model_id))
                version_num = int(row[1]) + 1
                self.db.execute(
                    "UPDATE models SET version_count = ?, latest_version = ? WHERE id = ?",
                    (int(row[0]) + 1, version_num, str(model_id)),
                )
            self.db.execute(
                "INSERT INTO model_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'candidate', NULL, NULL, ?, ?)",
                (
                    vid,
                    str(model_id),
                    version_num,
                    owner_uid,
                    now_ms,
                    str(payload.get("run_id") or ""),
                    str(payload.get("pod_id") or ""),
                    weights_path,
                    json.dumps(artifact) if artifact else None,
                    json.dumps({"summary": clean_summary}),
                    notes,
                    json.dumps(tags),
                ),
            )
        self._bump()
        return {"id": vid, "model_id": str(model_id), "version": version_num}

    def set_version_stage(self, version_id: str, next_stage: str, actor: str = "local") -> dict[str, Any]:
        if next_stage not in NEXT_STAGES:
            raise ValueError(f"Unknown stage {next_stage!r}.")
        now_ms = int(time.time() * 1000)
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT model_id, stage FROM model_versions WHERE id = ?", (version_id,)
            ).fetchone()
            if row is None:
                raise KeyError(version_id)
            model_id, current_stage = row
            if next_stage not in NEXT_STAGES.get(current_stage, []):
                raise ValueError(f"Illegal transition {current_stage} -> {next_stage}.")
            if next_stage == "production":
                self.db.execute(
                    "UPDATE model_versions SET stage = 'archived', promoted_at = ?, promoted_by_uid = ? "
                    "WHERE model_id = ? AND stage = 'production' AND id != ?",
                    (now_ms, actor, model_id, version_id),
                )
                self.db.execute(
                    "UPDATE models SET production_version_id = ? WHERE id = ?", (version_id, model_id)
                )
            elif current_stage == "production":
                self.db.execute(
                    "UPDATE models SET production_version_id = NULL WHERE id = ? AND production_version_id = ?",
                    (model_id, version_id),
                )
            self.db.execute(
                "UPDATE model_versions SET stage = ?, promoted_at = ?, promoted_by_uid = ? WHERE id = ?",
                (next_stage, now_ms, actor, version_id),
            )
            updated = self.db.execute(
                "SELECT id, model_id, version, owner_uid, created_at, run_id, pod_id, weights_path, "
                "weights_url, artifact, perf_metrics, stage, promoted_at, promoted_by_uid, notes, tags "
                "FROM model_versions WHERE id = ?",
                (version_id,),
            ).fetchone()
        self._bump()
        return self._version_row(updated)

    def delete_version(self, version_id: str) -> bool:
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT model_id FROM model_versions WHERE id = ?", (version_id,)
            ).fetchone()
            if row is None:
                return False
            model_id = row[0]
            self.db.execute("DELETE FROM model_versions WHERE id = ?", (version_id,))
            mrow = self.db.execute(
                "SELECT version_count, production_version_id FROM models WHERE id = ?", (model_id,)
            ).fetchone()
            if mrow is not None:
                next_count = max(0, int(mrow[0]) - 1)
                next_prod = None if mrow[1] == version_id else mrow[1]
                self.db.execute(
                    "UPDATE models SET version_count = ?, production_version_id = ? WHERE id = ?",
                    (next_count, next_prod, model_id),
                )
        self._bump()
        return True

    def delete_model(self, model_id: str) -> bool:
        with self.lock, self.db:
            self.db.execute("DELETE FROM model_versions WHERE model_id = ?", (model_id,))
            cur = self.db.execute("DELETE FROM models WHERE id = ?", (model_id,))
            deleted = cur.rowcount > 0
        if deleted:
            self._bump()
        return deleted

    def close(self) -> None:
        self.db.close()
