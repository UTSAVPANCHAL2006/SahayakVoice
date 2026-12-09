"""
WebSocket endpoint router for Sahayak Voice.
Streams real-time voice conversation turns on /ws/voice/{sessionId}.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket
from app.api.routes import SESSIONS
from app.tools.banking import findAccount
from app.ws.session import CALL_STATES, VoiceSessionHandler

router = APIRouter()
session_handler = VoiceSessionHandler()
log = logging.getLogger("sahayak.voice")


@router.websocket("/ws/voice/{sessionId}")
async def websocketVoiceEndpoint(
    websocket: WebSocket,
    sessionId: str,
    accountId: str | None = None,
):
    """Real-time bidirectional WebSocket voice connection.

    The account comes from the session created by POST /api/sessions. A client
    may also pass ?accountId=... so a call survives a backend restart.
    """
    account_id = (SESSIONS.get(sessionId) or {}).get("accountId") or accountId
    if sessionId not in CALL_STATES and not (account_id and findAccount(account_id)):
        await websocket.accept()
        await websocket.send_json({"type": "error", "message": "Unknown call session. Start the call again from the dashboard."})
        await websocket.close(code=4404)
        log.warning("rejected websocket for unknown session %s", sessionId)
        return

    await session_handler.handle(
        websocket=websocket,
        db=None,
        session_id=sessionId,
        account_id=account_id or "",
    )
