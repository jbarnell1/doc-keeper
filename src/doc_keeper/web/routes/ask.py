"""Ask page (ADR-048): saved conversations with a model on the 4070, answers as server-sent
events, and Confirm or Cancel for any change the model proposes."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from typing import Annotated, Any

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from doc_keeper.ask import actions, loop, repo, routing
from doc_keeper.ask import service as ask
from doc_keeper.db import settings as tunables
from doc_keeper.db.connection import session
from doc_keeper.documents import page_images
from doc_keeper.web.deps import get_conn
from doc_keeper.web.render import page

router = APIRouter()
log = logging.getLogger(__name__)
MAX_QUESTION = 4000
WARM_EVERY_S = 100  # models unload after 2 idle minutes (ADR-045)
STARTERS = (
    ("What expires soon?", "What expires in the next few months?"),
    ("Find a receipt", "Find the receipt for my most expensive purchase."),
    ("Plans and renewals", "Which plans renew next and what do they cost per year?"),
)
_background: set[asyncio.Task[None]] = set()


def _cfg(conn: sqlite3.Connection, ollama_url: str) -> loop.AgentConfig:
    return loop.AgentConfig(
        ollama_url,
        routing.Models(
            router=str(tunables.get(conn, "ask_router_model")),
            quick=str(tunables.get(conn, "ask_quick_model")),
            deep=str(tunables.get(conn, "ask_deep_model")),
        ),
    )


@router.get("/ask", response_class=HTMLResponse)
def ask_home(
    request: Request, conn: Annotated[sqlite3.Connection, Depends(get_conn)]
) -> HTMLResponse:
    who = ask.person(request.headers)
    return page(
        request,
        "ask.html",
        active="ask",
        conversations=repo.list_for(conn, who),
        starters=STARTERS,
        keep_days=repo.KEEP_DAYS,
    )


@router.get("/ask/c/{conversation_id}", response_class=HTMLResponse)
def conversation(
    conversation_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> HTMLResponse:
    found = repo.get(conn, ask.person(request.headers), conversation_id)
    if found is None:
        raise HTTPException(404, "No such conversation")
    return page(
        request,
        "ask_conversation.html",
        active="ask",
        conversation=found,
        turns=ask.turns(conn, conversation_id),
    )


@router.post("/ask/c/{conversation_id}/delete")
def delete(
    conversation_id: int,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_conn)],
) -> Response:
    repo.delete(conn, ask.person(request.headers), conversation_id)
    return Response(status_code=303, headers={"Location": "/ask"})


@router.post("/ask/messages", response_model=None)
async def send(request: Request) -> StreamingResponse | JSONResponse:
    body = await request.json()
    question = str(body.get("q") or "").strip()[:MAX_QUESTION]
    if not question:
        return JSONResponse({"error": "ask a question"}, status_code=422)
    who = ask.person(request.headers)
    settings = request.app.state.settings
    with session(settings.db_path) as conn:
        conversation_id = int(body.get("conversation_id") or 0)
        if conversation_id and repo.get(conn, who, conversation_id) is None:
            return JSONResponse({"error": "no such conversation"}, status_code=404)
        if not conversation_id:
            conversation_id = repo.create(conn, who, ask.title_for(question))
        repo.add_message(conn, conversation_id, "user", question)
        cfg = _cfg(conn, settings.ollama_url)
        sees_pages = bool(tunables.get(conn, "ask_sees_pages"))
        messages = ask.model_messages(conn, conversation_id)
        ask.hold_gpu(conn)
    first_new = len(messages)
    paperless = request.app.state.paperless

    async def see_pages(paperless_id: int, pages: list[int]) -> list[str]:
        def render() -> list[str]:
            return [
                base64.b64encode(
                    page_images.page_jpeg(paperless, settings, paperless_id, p)
                ).decode()
                for p in pages
            ]

        return await anyio.to_thread.run_sync(render)

    async def events() -> AsyncIterator[str]:
        model, sources, action_id = "", [], None
        yield _sse({"type": "conversation", "id": conversation_id})
        try:
            async for event in loop.run(
                messages, cfg=cfg, see_pages=see_pages if sees_pages else None
            ):
                if event["type"] == "model":
                    model = event["model"]
                elif event["type"] == "sources":
                    sources = event["items"]
                elif event["type"] == "propose":
                    with session(settings.db_path) as conn:
                        action_id = repo.add_action(
                            conn, conversation_id, event["tool"], event["args"], event["summary"]
                        )
                    event = {"type": "confirm", "id": action_id, "summary": event["summary"]}
                elif event["type"] == "tool":
                    event = {**event, "label": ask.tool_label(event["name"], event["args"])}
                yield _sse(event)
        finally:
            with session(settings.db_path) as conn:
                ask.save_turn(
                    conn,
                    conversation_id,
                    messages[first_new:],
                    model=model,
                    sources=sources,
                    action_id=action_id,
                )
                ask.release_gpu(conn)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


@router.post("/ask/actions/{action_id}")
async def decide(action_id: int, request: Request) -> JSONResponse:
    """Confirm runs the change the model proposed; Cancel drops it. Either way code writes the
    line the person sees."""
    body = await request.json()
    confirm = body.get("decision") == "confirm"
    settings = request.app.state.settings
    with session(settings.db_path) as conn:
        action = repo.get_action(conn, ask.person(request.headers), action_id)
    if action is None:
        return JSONResponse({"error": "no such change"}, status_code=404)
    if action.status != "pending":
        return JSONResponse({"status": action.status, "text": action.result or ""})
    if confirm:
        worked, text = await anyio.to_thread.run_sync(actions.run, action.tool, action.args)
        status = "done" if worked else "failed"
    else:
        status, text = "cancelled", "Cancelled. Nothing was changed."
    with session(settings.db_path) as conn:
        if not repo.finish_action(conn, action_id, status, text):
            current = repo.get_action(conn, ask.person(request.headers), action_id)
            return JSONResponse({"status": current.status if current else "gone", "text": ""})
        repo.add_message(
            conn,
            action.conversation_id,
            "assistant",
            text,
            meta={"action_result": action_id},
        )
    return JSONResponse({"status": status, "text": text})


@router.post("/ask/warm")
async def warm(request: Request) -> Response:
    """Opening Ask starts loading the quick model and the search model while the person types.
    They unload after two idle minutes to give the GPU back (ADR-045)."""
    state = request.app.state
    now = time.monotonic()
    if now - getattr(state, "ask_warmed_at", float("-inf")) >= WARM_EVERY_S:
        state.ask_warmed_at = now
        settings = state.settings
        with session(settings.db_path) as conn:
            cfg = _cfg(conn, settings.ollama_url)
        task = asyncio.create_task(_warm(cfg, settings.embed_model))
        _background.add(task)  # keep a reference until it finishes
        task.add_done_callback(_background.discard)
    return Response(status_code=204)


async def _warm(cfg: loop.AgentConfig, embed_model: str) -> None:
    """Ollama's preload: a request with no prompt. The context size matches the chat's, or
    Ollama would load the model a second time. Failures only mean a slower first answer."""
    try:
        async with httpx.AsyncClient(
            base_url=cfg.ollama_url, timeout=120, headers=loop.INTERACTIVE
        ) as http:
            await http.post(
                "/api/generate",
                json={
                    "model": cfg.models.quick,
                    "keep_alive": cfg.keep_alive,
                    "options": {"num_ctx": cfg.num_ctx},
                },
            )
            await http.post(
                "/api/embed",
                json={"model": embed_model, "input": "warm", "keep_alive": cfg.keep_alive},
            )
    except httpx.HTTPError as exc:
        log.info("Ask warm-up skipped: %s", exc)


@router.get("/ask/status")
async def gpu_status(request: Request) -> JSONResponse:
    """For the banner: can the 4070 answer now? Reads gpu-desktop's gateway /gpu from lab."""
    settings = request.app.state.settings
    with session(settings.db_path) as conn:
        util_max = int(tunables.get(conn, "gpu_util_max"))
    url = settings.gpu_status_url or settings.ollama_url.rstrip("/") + "/api/version"
    util = 0
    try:
        async with httpx.AsyncClient(timeout=4) as http:
            # Two readings a second apart: busy only if both are, so a model loading or a
            # moment of another app's work does not raise the banner.
            for i in range(2):
                reply = (await http.get(url)).raise_for_status().json()
                reading = int(reply.get("utilization_pct") or 0) if isinstance(reply, dict) else 0
                util = reading if i == 0 else min(util, reading)
                if i == 0 and util > util_max:
                    await asyncio.sleep(1)
                else:
                    break
    except (httpx.HTTPError, ValueError):
        return JSONResponse(
            {
                "state": "down",
                "message": "The 4070 on the GPU desktop is not answering, so Ask can't reply"
                " right now. Your conversations are still here.",
            }
        )
    if util > util_max:
        return JSONResponse(
            {
                "state": "busy",
                "message": "The 4070 is busy (a game or another app), so answers may wait.",
            }
        )
    return JSONResponse({"state": "ok", "message": ""})
