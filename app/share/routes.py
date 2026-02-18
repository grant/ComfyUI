"""
Share API routes. Register with the aiohttp app and user manager.
"""
from __future__ import annotations

import json
import logging
import os
from aiohttp import web

from app.share import service as share_service

ROUTES = web.RouteTableDef()
USER_MANAGER = None


def register_share_routes(app: web.Application, user_manager_instance) -> None:
    global USER_MANAGER
    USER_MANAGER = user_manager_instance
    app.add_routes(ROUTES)


def _get_user_id(request: web.Request) -> str | None:
    try:
        return USER_MANAGER.get_request_user_id(request)
    except Exception:
        return None


def _share_preview_url(shortcode: str, request: web.Request) -> str | None:
    """Build absolute URL for share preview image."""
    if not shortcode:
        return None
    base = request.url.origin()
    path = request.app.router["share_preview"].url_for(shortcode=shortcode)
    return str(base.join(path))


@ROUTES.post("/api/share")
async def create_share(request: web.Request) -> web.Response:
    """Create a share. Body: workflow_json, name, description? (JSON or multipart with preview)."""
    user_id = _get_user_id(request)
    if user_id is None:
        return web.json_response(
            {"error": "Unauthorized", "message": "User required to create share"},
            status=401,
        )

    workflow = None
    name = "Untitled"
    description = None
    expires_in = "never"
    password = None
    is_public = True
    preview_bytes = None

    content_type = request.content_type or ""
    logging.info("Share create content_type=%r", content_type)

    if "multipart/form-data" in content_type:
        reader = await request.multipart()
        part_index = 0
        while True:
            part = await reader.next()
            if part is None:
                break
            part_index += 1
            # aiohttp BodyPartReader: .name from Content-Disposition
            name_ = (getattr(part, "name", None) or "").strip()
            logging.info("Share create part %s name=%r", part_index, name_)
            if name_ == "workflow_json":
                try:
                    raw = await part.read()
                    logging.info("Share workflow_json part size=%s prefix=%r", len(raw), (raw[:200].decode("utf-8", errors="replace") if raw else ""))
                    workflow = json.loads(raw.decode("utf-8"))
                except Exception as e:
                    logging.warning("Share workflow_json part failed: %s", e)
            elif name_ == "preview":
                try:
                    preview_bytes = await part.read()
                    logging.info("Share preview part size=%s", len(preview_bytes) if preview_bytes else 0)
                except Exception as e:
                    logging.warning("Share preview read failed: %s", e)
            elif name_ == "name":
                try:
                    name = (await part.read()).decode("utf-8").strip() or name
                except Exception:
                    pass
            elif name_ == "description":
                try:
                    description = (await part.read()).decode("utf-8").strip() or description
                except Exception:
                    pass
            elif name_ == "expires_in":
                try:
                    expires_in = (await part.read()).decode("utf-8").strip() or expires_in
                except Exception:
                    pass
            elif name_ == "password":
                try:
                    password = (await part.read()).decode("utf-8").strip() or password
                except Exception:
                    pass
            else:
                # Consume any unrecognized part so the stream advances
                try:
                    await part.read()
                except Exception:
                    pass
    else:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON"}, status=400)
        workflow = body.get("workflow_json")
        name = (body.get("name") or "Untitled").strip() or "Untitled"
        description = (body.get("description") or "").strip() or None
        expires_in = body.get("expires_in") or "never"
        password = (body.get("password") or "").strip() or None
        is_public = body.get("is_public", True)

    if expires_in not in ("never", "7d", "30d"):
        expires_in = "never"
    if workflow is None:
        return web.json_response({"error": "workflow_json required"}, status=400)

    result = share_service.create_share(
        user_id=user_id,
        workflow_json=workflow,
        name=name,
        description=description,
        expires_in=expires_in,
        password=password,
        preview_path=None,
        is_public=is_public,
    )
    if not result:
        return web.json_response({"error": "Failed to create share (shortcode conflict)"}, status=500)

    shortcode = result["shortcode"]
    if preview_bytes:
        preview_path = share_service.save_preview_image(shortcode, preview_bytes)
        if preview_path:
            from app.database.db import create_session
            from sqlalchemy import text
            with create_session() as session:
                session.execute(
                    text("UPDATE shares SET preview_path = :p WHERE shortcode = :s"),
                    {"p": preview_path, "s": shortcode},
                )
                session.commit()

    base = request.url.origin()
    path = request.app.router["share_get"].url_for(shortcode=shortcode)
    url = str(base.join(path)).replace("/api/share/", "/share/")
    return web.json_response({
        "shortcode": shortcode,
        "url": f"{base}/share/{shortcode}",
        "expires_at": result.get("expires_at"),
    })


@ROUTES.get("/api/share/{shortcode}", name="share_get")
async def get_share(request: web.Request) -> web.Response:
    """Get share (public). Query: include_workflow=1 to get workflow_json; Header X-Share-Password for password."""
    shortcode = request.match_info.get("shortcode", "").strip()
    include_workflow = request.rel_url.query.get("include_workflow", "").lower() in ("1", "true", "yes")
    increment_view = not include_workflow
    password = request.headers.get("X-Share-Password") or request.rel_url.query.get("password") or ""
    logging.info(
        "[Share] GET /api/share/%s include_workflow=%s increment_view=%s (preview page = view)",
        shortcode,
        include_workflow,
        increment_view,
    )

    data = share_service.get_share(
        shortcode,
        include_workflow=include_workflow,
        password=password or None,
        increment_view=increment_view,
    )
    if data is None:
        return web.json_response({"error": "Not found", "message": "Share not found or expired"}, status=404)

    if data.get("password_required"):
        if shortcode:
            try:
                data["preview_image_url"] = _share_preview_url(shortcode, request)
            except Exception:
                data["preview_image_url"] = None
        return web.json_response(data)

    data.pop("preview_path", None)
    if shortcode:
        try:
            data["preview_image_url"] = _share_preview_url(shortcode, request)
        except Exception:
            data["preview_image_url"] = None
    if "workflow_json" in data:
        data["workflow"] = data.pop("workflow_json")
    return web.json_response(data)


@ROUTES.post("/api/share/{shortcode}/import", name="share_record_import")
async def record_share_import(request: web.Request) -> web.Response:
    """Record that a share was imported (increments import_count). No auth required."""
    shortcode = request.match_info.get("shortcode", "").strip()
    logging.info("[Share] POST /api/share/%s/import (increment import_count)", shortcode)
    share_service.increment_import_count(shortcode)
    return web.json_response({"ok": True})


@ROUTES.get("/api/share/{shortcode}/preview", name="share_preview")
async def get_share_preview(request: web.Request) -> web.Response:
    """Serve preview image for a share. No password required so preview works for password-protected shares."""
    shortcode = request.match_info.get("shortcode", "").strip()
    preview_path = share_service.get_share_preview_path(shortcode)
    if not preview_path or not os.path.isfile(preview_path):
        return web.Response(status=404)
    return web.FileResponse(preview_path, headers={"Cache-Control": "public, max-age=3600"})


@ROUTES.get("/api/share", name="share_list")
async def list_shares(request: web.Request) -> web.Response:
    """List current user's shares."""
    user_id = _get_user_id(request)
    if user_id is None:
        return web.json_response({"error": "Unauthorized"}, status=401)
    shares = share_service.list_shares(user_id)
    return web.json_response({"shares": shares})


@ROUTES.patch("/api/share/{shortcode}", name="share_patch")
async def update_share(request: web.Request) -> web.Response:
    """Update share. Body: expires_in?, password?, is_public?."""
    user_id = _get_user_id(request)
    if user_id is None:
        return web.json_response({"error": "Unauthorized"}, status=401)
    shortcode = request.match_info.get("shortcode", "").strip()
    try:
        body = await request.json() if request.body_exists else {}
    except Exception:
        body = {}
    expires_in = body.get("expires_in")
    password = body.get("password")
    is_public = body.get("is_public")
    ok = share_service.update_share(shortcode, user_id, expires_in=expires_in, password=password, is_public=is_public)
    if not ok:
        return web.json_response({"error": "Not found"}, status=404)
    return web.json_response({"ok": True})


@ROUTES.delete("/api/share/{shortcode}", name="share_delete")
async def delete_share(request: web.Request) -> web.Response:
    """Delete share."""
    user_id = _get_user_id(request)
    if user_id is None:
        return web.json_response({"error": "Unauthorized"}, status=401)
    shortcode = request.match_info.get("shortcode", "").strip()
    ok = share_service.delete_share(shortcode, user_id)
    if not ok:
        return web.json_response({"error": "Not found"}, status=404)
    return web.json_response({"ok": True})
