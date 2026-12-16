"""Separate, production-only operator API. Never mounted inside the Friday review."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import Field

from app.api.deps import CurrentUser, DbSession
from app.services.ads_automation import execution
from app.services.ads_automation.live_authority import Input, Stop, enabled
from app.services.ads_automation.live_store import Ledger
from app.services.ads_automation.review import RequestChange


class GatedRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def route(request: Request):
            if not enabled():
                raise HTTPException(404, "Esecuzione Ads non disponibile.")
            try:
                return await handle(request)
            except Stop as exc:
                raise HTTPException(409, str(exc)) from exc

        return route


router = APIRouter(prefix="/{account_id}/{campaign_id}", route_class=GatedRoute)


async def authorized(account_id: UUID, campaign_id: str, user: CurrentUser, db: DbSession):
    try:
        return await Ledger.lock(db, account_id, campaign_id, user.id)
    except Stop:
        raise HTTPException(403, "Manca l’autorizzazione per questa campagna.") from None


def scheduled(request):
    scheduler = getattr(request.app.state, "scheduler", None)
    return bool(scheduler and scheduler.running and scheduler.get_job("ads-execution"))


class Confirm(Input):
    operation: UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    acknowledgement: Literal["APPLICA SU AMAZON"]


class Undo(Input):
    operation: UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    acknowledgement: Literal["ANNULLA SU AMAZON"]


@router.get("")
async def status(ledger: Ledger = Depends(authorized)):
    return await ledger.detail()


@router.post("/evidence")
async def receive(request: Request, signature: str = Header(alias="X-Ads-Signature"),
                  ledger: Ledger = Depends(authorized)):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Formato non valido.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 5 * 1024 * 1024:
            raise HTTPException(413, "Rilevamento troppo grande.")
        raw.extend(chunk)
    ledger.receive(bytes(raw), signature)
    return await ledger.detail()


@router.post("/preview")
async def preview(request: Request, change: RequestChange, ledger: Ledger = Depends(authorized)):
    await execution.preview(ledger, change, scheduled(request))
    return await ledger.detail()


@router.post("/confirm")
async def confirm(request: Request, confirmation: Confirm, ledger: Ledger = Depends(authorized)):
    result = await execution.confirm(ledger, confirmation.operation, confirmation.digest, scheduled(request))
    return await result.detail()


@router.post("/undo")
async def undo(confirmation: Undo, ledger: Ledger = Depends(authorized)):
    result = await execution.undo(ledger, confirmation.operation, confirmation.digest)
    return await result.detail()
