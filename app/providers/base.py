from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Optional

GetAudio = Callable[[], Awaitable[Optional[bytes]]]
OnAudio = Callable[[bytes], Awaitable[None]]
OnInputTranscript = Callable[[str, bool], None]
OnOutputTranscript = Callable[[str, bool, bool], None]
OnTick = Callable[[Any], Awaitable[None]]


class BaseRealtimeProvider(ABC):
    """统一实时语音接口：会中即时双向音频（体验对齐 Gemini Live / Realtime）。"""

    name: str = "base"
    display_name: str = "Base"

    @abstractmethod
    async def run_session(
        self,
        *,
        system_prompt: str,
        get_audio_chunk: GetAudio,
        on_audio_output: OnAudio,
        on_input_transcript: OnInputTranscript,
        on_output_transcript: OnOutputTranscript,
        should_stop: Callable[[], bool],
        on_tick: Optional[OnTick] = None,
    ) -> None:
        raise NotImplementedError
