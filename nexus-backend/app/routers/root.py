"""Top-level routing endpoints (not agent-specific).

`POST /handle` is what n8n calls: classify → dispatch to the agent → reply.
`POST /router/classify` exposes just the classification step for debugging.
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import dispatch, richtext
from ..adapter import Caller
from .. import router as agent_router
from ..config import get_settings

log = logging.getLogger(__name__)

router = APIRouter(tags=["router"])


class MessageRequest(BaseModel):
    message: str
    # The Telegram user who sent it, checked against TELEGRAM_OWNER_ID.
    user_id: Optional[int] = None


class ClassifyResponse(BaseModel):
    agent: str  # "family" | a registered app | "unknown"


class TextResponse(BaseModel):
    text: str


@router.post("/router/classify", response_model=ClassifyResponse)
async def classify(req: MessageRequest) -> ClassifyResponse:
    return ClassifyResponse(agent=await agent_router.classify(req.message))


def _check_owner(user_id: Optional[int]) -> None:
    """Reject anyone but the configured owner. The message body is never
    logged — a rejected sender's content isn't ours to keep."""
    owner = get_settings().telegram_owner_id
    if not owner:
        return
    if user_id != owner:
        log.warning("rejected /handle from telegram user %s", user_id)
        raise HTTPException(status_code=403, detail="not authorised")


@router.post("/handle", response_model=TextResponse)
async def handle(req: MessageRequest) -> TextResponse:
    _check_owner(req.user_id)
    reply = await dispatch.process_message(
        req.message, Caller(user=str(req.user_id or 0), channel="telegram"))
    text = richtext.to_plain(reply.text, reply.format)  # n8n sends plain text only
    if reply.confirm:
        # n8n replies with text only; buttons need the native gateway (M4).
        text += "\n\n(Confirming needs Telegram buttons: native gateway, ROADMAP M4.)"
    return TextResponse(text=text)
