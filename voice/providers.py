"""Build OpenAI-compatible LLM, STT, and TTS services for Pipecat from config.yaml."""

from __future__ import annotations

from core.config import AppConfig


def make_llm(c: AppConfig):
    from pipecat.services.openai.llm import OpenAILLMService

    return OpenAILLMService(
        api_key=c.llm.api_key,
        base_url=c.llm.base_url,
        settings=OpenAILLMService.Settings(
            model=c.llm.model,
            temperature=c.llm.temperature,
            max_completion_tokens=c.llm.max_completion_tokens,
            extra=c.llm.extra,
        ),
    )


def make_stt(c: AppConfig):
    from pipecat.services.openai.stt import OpenAISTTService
    from pipecat.transcriptions.language import Language

    return OpenAISTTService(
        api_key=c.stt.api_key,
        base_url=c.stt.base_url,
        language=Language.EN,
        settings=OpenAISTTService.Settings(model=c.stt.model),
    )


def make_tts(c: AppConfig):
    from pipecat.services.openai.tts import OpenAITTSService

    return OpenAITTSService(
        api_key=c.tts.api_key,
        base_url=c.tts.base_url,
        settings=OpenAITTSService.Settings(model=c.tts.model, voice=c.tts.voice),
    )
