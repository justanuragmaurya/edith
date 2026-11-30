"""Entry point for the Pipecat voice loop (run after installing `uv sync --extra voice`)."""

from __future__ import annotations

import asyncio
import logging

from core.config import load_config
from voice.prompts import build_system_prompt
from voice.providers import make_llm, make_stt, make_tts

logger = logging.getLogger("edith.voice")


async def run_voice_loop() -> None:
    cfg = load_config()
    try:
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.runner import PipelineRunner
        from pipecat.pipeline.task import PipelineTask
        from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
        from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams
    except ImportError as exc:
        raise SystemExit(
            "Pipecat voice dependencies are not installed. "
            "Install portaudio19-dev, then run: uv sync --extra voice"
        ) from exc

    transport = LocalAudioTransport(
        LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=cfg.audio.in_sample_rate,
            audio_out_sample_rate=cfg.audio.out_sample_rate,
        )
    )

    stt = make_stt(cfg)
    llm = make_llm(cfg)
    tts = make_tts(cfg)

    system_prompt = build_system_prompt(cfg)
    context = OpenAILLMContext(messages=[{"role": "system", "content": system_prompt}])
    context_aggregator = llm.create_context_aggregator(context)

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            context_aggregator.user(),
            llm,
            tts,
            transport.output(),
            context_aggregator.assistant(),
        ]
    )
    task = PipelineTask(pipeline)
    runner = PipelineRunner()
    logger.info("Starting EDITH voice loop (brain=%s, mode=%s)", cfg.llm.model, cfg.persona.mode)
    await runner.run(task)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_voice_loop())
