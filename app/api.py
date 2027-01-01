from __future__ import annotations

import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .config import AppConfig
from .refresh_service import RefreshService

logger = logging.getLogger(__name__)

RELEVANT_EVENTS = {"media.scrobble"}


def _secret_matches(candidate: str | None, secret: str | None) -> bool:
    if not candidate or not secret:
        return False
    # compare_digest rejects non-ASCII strings, so compare bytes.
    return hmac.compare_digest(candidate.encode("utf-8"), secret.encode("utf-8"))


def create_app(config: AppConfig, token: str, webhook_secret: str | None) -> FastAPI:
    service = RefreshService(config, token)
    webhook_user_ids = {
        account_id: account.user_id
        for account in config.accounts
        for account_id in (account.user_id, account.plex_user_id)
        if account_id is not None
    }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.refresh_service = service
        service.start()
        service.enqueue("startup")
        logger.info("Application started | version=%s", os.getenv("APP_VERSION", "unknown"))
        yield
        await service.stop()

    app = FastAPI(title="Franchise Collections", version="0.1.0", lifespan=lifespan)

    @app.post("/webhook/plex/{secret}")
    async def plex_webhook(secret: str, request: Request):
        if not _secret_matches(secret, webhook_secret):
            logger.warning("Rejected webhook with invalid secret")
            raise HTTPException(status_code=401, detail="Invalid webhook secret")
        try:
            form = await request.form()
            payload: Any = form.get("payload")
            if hasattr(payload, "read"):
                payload = await payload.read()
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8")
            if not isinstance(payload, str):
                raise ValueError("Missing multipart 'payload' field")
            body = json.loads(payload)
            if not isinstance(body, dict):
                raise ValueError("Webhook payload must be a JSON object")
        except Exception as exc:
            logger.warning("Rejected malformed Plex webhook: %s", exc)
            raise HTTPException(status_code=400, detail="Malformed webhook payload") from exc

        event = str(body.get("event", ""))
        account = body.get("Account") or {}
        account_id = account.get("id") if isinstance(account, dict) else None
        account_name = (account.get("title") or account.get("name")) if isinstance(account, dict) else None
        account_label = account_name or (str(account_id) if account_id is not None else "unknown")
        server = body.get("Server") or {}
        server_uuid = server.get("uuid") if isinstance(server, dict) else None
        metadata = body.get("Metadata") or {}
        media_key = metadata.get("ratingKey") if isinstance(metadata, dict) else None
        media_title = metadata.get("title") if isinstance(metadata, dict) else None
        try:
            user_id = int(account_id) if account_id is not None else None
        except (TypeError, ValueError):
            user_id = None
        media_type = str(metadata.get("type", "")).casefold() if isinstance(metadata, dict) else ""
        library_section_id = metadata.get("librarySectionID") if isinstance(metadata, dict) else None

        def ignored(reason: str) -> JSONResponse:
            logger.debug(
                "Webhook ignored | account=%r | account_id=%s | event=%s | media=%r | media_type=%s | reason=%s",
                account_label,
                account_id,
                event or "unknown",
                media_title or "unknown",
                media_type or "unknown",
                reason,
            )
            return JSONResponse({"status": "ignored", "event": event or "unknown", "reason": reason})

        if event not in RELEVANT_EVENTS:
            return ignored("event not handled")
        configured_user_id = webhook_user_ids.get(user_id) if user_id is not None else None
        if configured_user_id is None and user_id is not None and user_id == service.owner_plex_id:
            configured_user_id = 1
        if configured_user_id is None:
            return ignored("account mismatch")
        if service.server_uuid and server_uuid != service.server_uuid:
            return ignored("wrong server")
        if media_type != "movie":
            return ignored("not a movie")
        if config.plex.library_id is not None and str(library_section_id) != str(config.plex.library_id):
            return ignored("wrong library")

        logger.info(
            "Webhook received | account=%r | account_id=%s | event=%s | media=%r | media_type=%s | library_section_id=%s | server_uuid=%s | media_key=%s",
            account_label,
            account_id,
            event,
            media_title or "unknown",
            media_type,
            library_section_id,
            server_uuid,
            media_key,
        )
        service.enqueue(f"webhook:{event}", configured_user_id, str(media_key) if media_key is not None else None)
        return JSONResponse({"status": "queued", "event": event})

    @app.post("/refresh")
    async def manual_refresh(request: Request):
        supplied = request.headers.get("x-refresh-token")
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            bearer = authorization[7:].strip()
            if bearer:
                supplied = bearer
        if not _secret_matches(supplied, webhook_secret):
            raise HTTPException(status_code=401, detail="Valid X-Refresh-Token or Bearer token required")
        accepted = service.enqueue("manual", force=True)
        return JSONResponse({"status": "queued" if accepted else "coalesced", "accepted": True})

    @app.get("/health")
    async def health():
        healthy = service.plex_connected and not service.last_error
        summary = None
        if service.last_result is not None:
            summary = {
                str(uid): {
                    "recommendations": len(report.recommendations),
                    "add": len(report.additions),
                    "remove": len(report.removals),
                    "dry_run": report.dry_run,
                }
                for uid, report in service.last_result.items()
            }
        accounts = {}
        for account in config.accounts:
            uid = account.user_id
            error = service.account_errors.get(uid)
            success = service.last_success.get(uid)
            accounts[str(uid)] = {
                "name": account.name,
                "status": "error" if error else "ok" if success else "pending",
                "last_success": success.isoformat(timespec="seconds") if success else None,
                "error": error,
            }
        return {
            "status": "ok" if healthy else "degraded",
            "plex_connected": service.plex_connected,
            "refresh_in_progress": service.is_refreshing,
            "last_error": service.last_error,
            "accounts": accounts,
            "last_refresh_summary": summary,
        }

    return app
