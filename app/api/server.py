from __future__ import annotations

import threading
from typing import Any, Callable, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.state import AppState, MeetingStatus


class SpeakBody(BaseModel):
    allow: bool = Field(..., description="true=允许发言，false=禁止发言")


class MuteBody(BaseModel):
    muted: bool = Field(..., description="true=阿明禁言（忽略唤醒词），false=取消禁言待唤醒")


class SummaryBody(BaseModel):
    save: bool = True


class RenameSpeakerBody(BaseModel):
    old_label: str = Field(..., description="原说话人标签，如 说话人1")
    new_name: str = Field(..., description="新名称，如 王总")


class BookmarkBody(BaseModel):
    note: str = ""


class NextMeetingBody(BaseModel):
    save_prev_summary: bool = True


class AskTranscriptBody(BaseModel):
    question: str = Field(..., description="针对当前或指定历史会议记录的文字提问")
    session_id: Optional[str] = Field(default=None, description="可选历史会议文件夹编号；为空表示当前会议")


def create_app(
    state: AppState,
    *,
    start_meeting: Callable[[], dict[str, Any]],
    stop_meeting: Callable[[], dict[str, Any]],
    get_transcript: Callable[[], dict[str, Any]],
    make_summary: Callable[[bool], dict[str, Any]],
    rename_speaker: Optional[Callable[[str, str], int]] = None,
    add_bookmark: Optional[Callable[[str], dict[str, Any]]] = None,
    next_meeting: Optional[Callable[[bool], dict[str, Any]]] = None,
    list_history: Optional[Callable[[str], list[dict[str, Any]]]] = None,
    ask_question: Optional[Callable[[str, Optional[str]], dict[str, Any]]] = None,
) -> FastAPI:
    app = FastAPI(title="Win Meeting Assistant Local API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/status")
    def status() -> dict[str, Any]:
        return state.snapshot()

    @app.post("/v1/meeting/start")
    def meeting_start() -> dict[str, Any]:
        try:
            return start_meeting()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/meeting/stop")
    def meeting_stop() -> dict[str, Any]:
        try:
            return stop_meeting()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/meeting/next")
    def meeting_next(body: NextMeetingBody | None = None) -> dict[str, Any]:
        if next_meeting is None:
            raise HTTPException(status_code=400, detail="当前未启用开启下一场会议接口")
        save_prev = True if body is None else bool(body.save_prev_summary)
        try:
            return next_meeting(save_prev)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/speak/allow")
    def speak_allow() -> dict[str, Any]:
        return state.set_allow_speak(True)

    @app.post("/v1/speak/forbid")
    def speak_forbid() -> dict[str, Any]:
        return state.set_allow_speak(False)

    @app.post("/v1/speak")
    def speak_set(body: SpeakBody) -> dict[str, Any]:
        return state.set_allow_speak(body.allow)

    @app.post("/v1/speak/toggle")
    def speak_toggle() -> dict[str, Any]:
        return state.toggle_allow_speak()

    @app.post("/v1/speak/nudge")
    def speak_nudge() -> dict[str, Any]:
        return state.request_speak_now()

    @app.post("/v1/speak/mute")
    def speak_mute(body: MuteBody) -> dict[str, Any]:
        return state.set_hard_muted(body.muted)

    @app.get("/v1/transcript")
    def transcript() -> dict[str, Any]:
        return get_transcript()

    @app.post("/v1/summary")
    def summary(body: SummaryBody | None = None) -> dict[str, Any]:
        save = True if body is None else body.save
        try:
            return make_summary(save)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/speakers/rename")
    def api_rename_speaker(body: RenameSpeakerBody) -> dict[str, Any]:
        if rename_speaker is None:
            raise HTTPException(status_code=400, detail="当前未启用说话人改名接口")
        changed = rename_speaker(body.old_label, body.new_name)
        return {"ok": True, "old_label": body.old_label, "new_name": body.new_name, "changed": changed}

    @app.post("/v1/bookmark")
    def api_add_bookmark(body: BookmarkBody | None = None) -> dict[str, Any]:
        if add_bookmark is None:
            raise HTTPException(status_code=400, detail="当前未启用标重点接口")
        try:
            return add_bookmark("" if body is None else body.note)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/history")
    def api_list_history(q: str = "") -> dict[str, Any]:
        if list_history is None:
            return {"sessions": []}
        return {"sessions": list_history(q)}

    @app.post("/v1/transcript/ask")
    def api_ask_transcript(body: AskTranscriptBody) -> dict[str, Any]:
        if ask_question is None:
            raise HTTPException(status_code=400, detail="当前未启用问会议记录接口")
        try:
            return ask_question(body.question, body.session_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


def start_api_server(
    app: FastAPI,
    *,
    host: str,
    port: int,
) -> tuple[uvicorn.Server, threading.Thread]:
    # pythonw.exe 无控制台时 sys.stderr 为 None，传 log_config=None 避免 uvicorn 初始化 formatter 失败。
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        log_config=None,
    )
    server = uvicorn.Server(config)

    def _run() -> None:
        server.run()

    thread = threading.Thread(target=_run, name="local-api", daemon=True)
    thread.start()
    return server, thread
