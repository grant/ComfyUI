"""
Share link service: create, get, list, update, delete shares.
Stores workflow JSON and metadata; derives required_nodes and required_models from workflow.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import string
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database.db import create_session, dependencies_available
from sqlalchemy import text

SHORTCODE_CHARS = string.ascii_letters + string.digits
SHORTCODE_LENGTH = 8

# Widget value keys that commonly hold model filenames (for extraction)
MODEL_EXTENSIONS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".pkl", ".sft")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_expires_at(value: Any) -> datetime | None:
    """Parse expires_at from DB (SQLite may return str). Return naive UTC datetime or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        # Already datetime; ensure naive for comparison
        if value.tzinfo is not None:
            value = value.replace(tzinfo=None)
        return value
    if isinstance(value, str):
        try:
            # SQLite often stores as "YYYY-MM-DD HH:MM:SS" or with microseconds
            if "T" in value:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
            return datetime.strptime(value[:26], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=None)
        except ValueError:
            try:
                return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=None)
            except ValueError:
                return None
    return None


def generate_shortcode() -> str:
    """Generate an 8-character alphanumeric shortcode."""
    return "".join(random.choices(SHORTCODE_CHARS, k=SHORTCODE_LENGTH))


def _extract_required_nodes(workflow: dict[str, Any]) -> list[str]:
    """Extract unique node types from workflow JSON."""
    out: set[str] = set()
    nodes = workflow.get("nodes") or []
    for n in nodes:
        if isinstance(n, dict) and n.get("type"):
            out.add(str(n["type"]))
    for sub in workflow.get("definitions", {}).get("subgraphs") or []:
        for n in (sub.get("nodes") or []):
            if isinstance(n, dict) and n.get("type"):
                out.add(str(n["type"]))
    return sorted(out)


def _collect_strings_from(obj: Any, into: set[str]) -> None:
    """Recursively collect strings that look like model filenames from widgets_values etc."""
    if isinstance(obj, str):
        s = obj.strip()
        if s and any(s.endswith(ext) or ext in s for ext in MODEL_EXTENSIONS):
            into.add(s)
        return
    if isinstance(obj, list):
        for x in obj:
            _collect_strings_from(x, into)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_strings_from(v, into)
        return


def _extract_required_models(workflow: dict[str, Any]) -> list[str]:
    """Extract model filenames from workflow (widgets_values, etc.). Best-effort."""
    out: set[str] = set()
    for n in workflow.get("nodes") or []:
        if isinstance(n, dict) and "widgets_values" in n:
            _collect_strings_from(n["widgets_values"], out)
    for sub in workflow.get("definitions", {}).get("subgraphs") or []:
        for n in sub.get("nodes") or []:
            if isinstance(n, dict) and "widgets_values" in n:
                _collect_strings_from(n["widgets_values"], out)
    if isinstance(workflow.get("models"), list):
        for m in workflow["models"]:
            if isinstance(m, dict) and m.get("name"):
                out.add(str(m["name"]))
            elif isinstance(m, str):
                out.add(m)
    return sorted(out)


def _hash_password(password: str, shortcode: str) -> str:
    return hashlib.sha256((password + shortcode).encode("utf-8")).hexdigest()


def _verify_password(password: str, shortcode: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    return _hash_password(password, shortcode) == stored_hash


def _share_previews_dir() -> str:
    from folder_paths import get_output_directory
    d = os.path.join(get_output_directory(), "share_previews")
    os.makedirs(d, exist_ok=True)
    return d


def create_share(
    user_id: str,
    workflow_json: dict[str, Any],
    name: str,
    description: str | None = None,
    expires_in: str | None = "never",
    password: str | None = None,
    preview_path: str | None = None,
    is_public: bool = True,
) -> dict[str, Any] | None:
    """Create a share. Returns share row as dict or None on conflict."""
    if not dependencies_available():
        return None
    shortcode = generate_shortcode()
    required_nodes = json.dumps(_extract_required_nodes(workflow_json))
    required_models = json.dumps(_extract_required_models(workflow_json))
    now = _utcnow()
    expires_at = None
    if expires_in == "7d":
        expires_at = now + timedelta(days=7)
    elif expires_in == "30d":
        expires_at = now + timedelta(days=30)
    password_hash = _hash_password(password, shortcode) if password else None
    workflow_str = json.dumps(workflow_json)

    with create_session() as session:
        for _ in range(50):
            try:
                session.execute(
                    text("""
                        INSERT INTO shares (
                            shortcode, user_id, workflow_json, name, description,
                            preview_path, password_hash, expires_at, view_count, import_count,
                            created_at, is_public, required_nodes, required_models
                        ) VALUES (
                            :shortcode, :user_id, :workflow_json, :name, :description,
                            :preview_path, :password_hash, :expires_at, 0, 0,
                            :created_at, :is_public, :required_nodes, :required_models
                        )
                    """),
                    {
                        "shortcode": shortcode,
                        "user_id": user_id,
                        "workflow_json": workflow_str,
                        "name": name[:512] if name else "Untitled",
                        "description": description[:4096] if description else None,
                        "preview_path": preview_path,
                        "password_hash": password_hash,
                        "expires_at": expires_at,
                        "created_at": now,
                        "is_public": 1 if is_public else 0,
                        "required_nodes": required_nodes,
                        "required_models": required_models,
                    },
                )
                session.commit()
                return {
                    "shortcode": shortcode,
                    "user_id": user_id,
                    "name": name or "Untitled",
                    "description": description,
                    "preview_path": preview_path,
                    "expires_at": expires_at.isoformat() if expires_at else None,
                    "created_at": now.isoformat(),
                    "is_public": is_public,
                    "view_count": 0,
                    "import_count": 0,
                    "required_nodes": json.loads(required_nodes),
                    "required_models": json.loads(required_models),
                }
            except Exception as e:
                if "UNIQUE" in str(e) or "IntegrityError" in str(e) or "unique" in str(e).lower():
                    shortcode = generate_shortcode()
                    continue
                logging.exception("create_share failed")
                raise
    return None


def get_share(
    shortcode: str,
    *,
    include_workflow: bool = False,
    password: str | None = None,
    increment_view: bool = False,
) -> dict[str, Any] | None:
    """Get share by shortcode. Returns None if not found, expired, or password required and wrong."""
    if not dependencies_available():
        return None
    shortcode = (shortcode or "").strip()
    if not shortcode or len(shortcode) != SHORTCODE_LENGTH:
        return None

    with create_session() as session:
        row = session.execute(
            text("""
                SELECT shortcode, user_id, workflow_json, name, description, preview_path,
                       password_hash, expires_at, view_count, import_count, created_at,
                       is_public, required_nodes, required_models
                FROM shares WHERE shortcode = :shortcode
            """),
            {"shortcode": shortcode},
        ).fetchone()
        if not row:
            return None
        shortcode, user_id, workflow_json, name, description, preview_path, password_hash, expires_at, view_count, import_count, created_at, is_public, required_nodes, required_models = row
        expires_dt = _parse_expires_at(expires_at)
        if expires_dt is not None and expires_dt < _utcnow():
            return None
        if password_hash and not _verify_password(password or "", shortcode, password_hash):
            if include_workflow:
                return None
            return {
                "shortcode": shortcode,
                "password_required": True,
                "name": name,
                "description": description,
                "node_count": len(json.loads(required_nodes)) if required_nodes else 0,
                "required_nodes": json.loads(required_nodes) if required_nodes else [],
                "required_models": json.loads(required_models) if required_models else [],
            }
        # Only increment view count when we actually show the preview (not on password gate)
        if increment_view:
            old_count = int(view_count)
            logging.info("[Share] DB UPDATE view_count+1 shortcode=%s (before: %s)", shortcode, old_count)
            session.execute(
                text("UPDATE shares SET view_count = view_count + 1 WHERE shortcode = :shortcode"),
                {"shortcode": shortcode},
            )
            session.commit()
            view_count = old_count + 1
            logging.info("[Share] DB view_count updated shortcode=%s view_count=%s", shortcode, view_count)
        workflow = json.loads(workflow_json) if workflow_json else None
        required_nodes_list = json.loads(required_nodes) if required_nodes else []
        required_models_list = json.loads(required_models) if required_models else []
        out = {
            "shortcode": shortcode,
            "user_id": user_id,
            "name": name,
            "description": description,
            "preview_path": preview_path,
            "expires_at": expires_at.isoformat() if hasattr(expires_at, "isoformat") else (str(expires_at) if expires_at else None),
            "view_count": int(view_count),
            "import_count": int(import_count),
            "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at),
            "is_public": bool(is_public),
            "node_count": len(required_nodes_list),
            "required_nodes": required_nodes_list,
            "required_models": required_models_list,
        }
        if include_workflow:
            out["workflow_json"] = workflow
        return out


def list_shares(user_id: str) -> list[dict[str, Any]]:
    """List shares for a user."""
    if not dependencies_available():
        return []
    with create_session() as session:
        rows = session.execute(
            text("""
                SELECT shortcode, name, view_count, import_count, created_at, expires_at
                FROM shares WHERE user_id = :user_id ORDER BY created_at DESC
            """),
            {"user_id": user_id},
        ).fetchall()
        out = [
            {
                "shortcode": r[0],
                "name": r[1],
                "views": int(r[2]),
                "imports": int(r[3]),
                "created_at": r[4].isoformat() if hasattr(r[4], "isoformat") else str(r[4]),
                "expires_at": r[5].isoformat() if r[5] and hasattr(r[5], "isoformat") else (str(r[5]) if r[5] else None),
            }
            for r in rows
        ]
        logging.info("[Share] list_shares user_id=%s count=%s view_counts=%s", user_id, len(out), [s["views"] for s in out])
        return out


def update_share(
    shortcode: str,
    user_id: str,
    *,
    expires_in: str | None = None,
    password: str | None = None,
    is_public: bool | None = None,
) -> bool:
    """Update share. Returns True if updated."""
    if not dependencies_available():
        return False
    with create_session() as session:
        row = session.execute(
            text("SELECT user_id FROM shares WHERE shortcode = :shortcode"),
            {"shortcode": shortcode},
        ).fetchone()
        if not row or row[0] != user_id:
            return False
        now = _utcnow()
        expires_at = None
        if expires_in == "7d":
            expires_at = now + timedelta(days=7)
        elif expires_in == "30d":
            expires_at = now + timedelta(days=30)
        elif expires_in == "never":
            expires_at = None
        updates = []
        params = {"shortcode": shortcode}
        if expires_in is not None:
            updates.append("expires_at = :expires_at")
            params["expires_at"] = expires_at
        if password is not None:
            updates.append("password_hash = :password_hash")
            params["password_hash"] = _hash_password(password, shortcode) if password else None
        if is_public is not None:
            updates.append("is_public = :is_public")
            params["is_public"] = 1 if is_public else 0
        if not updates:
            return True
        session.execute(
            text("UPDATE shares SET " + ", ".join(updates) + " WHERE shortcode = :shortcode"),
            params,
        )
        session.commit()
        return True


def delete_share(shortcode: str, user_id: str) -> bool:
    """Delete share. Returns True if deleted."""
    if not dependencies_available():
        return False
    with create_session() as session:
        row = session.execute(
            text("SELECT user_id, preview_path FROM shares WHERE shortcode = :shortcode"),
            {"shortcode": shortcode},
        ).fetchone()
        if not row or row[0] != user_id:
            return False
        session.execute(text("DELETE FROM shares WHERE shortcode = :shortcode"), {"shortcode": shortcode})
        session.commit()
        if row[1]:
            try:
                if os.path.isabs(row[1]) and os.path.isfile(row[1]):
                    os.remove(row[1])
            except OSError:
                pass
        return True


def get_share_preview_path(shortcode: str) -> str | None:
    """Return preview_path for a share if it exists and is not expired. No password required."""
    if not dependencies_available():
        return None
    shortcode = (shortcode or "").strip()
    if not shortcode or len(shortcode) != SHORTCODE_LENGTH:
        return None
    with create_session() as session:
        row = session.execute(
            text("""
                SELECT preview_path, expires_at FROM shares WHERE shortcode = :shortcode
            """),
            {"shortcode": shortcode},
        ).fetchone()
        if not row:
            return None
        preview_path, expires_at = row
        expires_dt = _parse_expires_at(expires_at)
        if expires_dt is not None and expires_dt < _utcnow():
            return None
        return preview_path


def increment_import_count(shortcode: str) -> None:
    if not dependencies_available():
        return
    with create_session() as session:
        session.execute(
            text("UPDATE shares SET import_count = import_count + 1 WHERE shortcode = :shortcode"),
            {"shortcode": shortcode},
        )
        session.commit()


def save_preview_image(shortcode: str, data: bytes) -> str | None:
    """Save preview image to disk; return stored path or None."""
    try:
        d = _share_previews_dir()
        path = os.path.join(d, f"{shortcode}.png")
        with open(path, "wb") as f:
            f.write(data)
        return path
    except OSError as e:
        logging.warning("save_preview_image failed: %s", e)
        return None
