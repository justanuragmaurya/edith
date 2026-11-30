"""OpenAI-compatible /v1/audio/speech server backed by Chatterbox Turbo (or Multilingual)."""

from __future__ import annotations

import asyncio
import io
import logging
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

logger = logging.getLogger("tts_server")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

SAMPLE_RATE = 24000
ROOT_DIR = Path(__file__).resolve().parent.parent


class SpeechRequest(BaseModel):
    model: str = "chatterbox-turbo"
    input: str
    voice: str = "alloy"
    response_format: str = "pcm"  # pcm | wav
    speed: float | None = None


def _load_tts_config() -> dict[str, Any]:
    cfg_path = ROOT_DIR / "config.yaml"
    if not cfg_path.exists():
        return {"engine": "turbo", "device": "auto", "voices": {}}
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return raw.get("tts_server", {})


def _pcm_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class TTSEngineState:
    def __init__(self) -> None:
        self.engine: str = "uninitialized"
        self.device: str = "cpu"
        self.model: Any = None
        self.conds: dict[str, Any] = {}
        self.warmup_sec: float = 0.0
        self.lock = asyncio.Lock()

    def load(self) -> None:
        import torch

        cfg = _load_tts_config()
        engine = cfg.get("engine", "turbo")
        req_device = cfg.get("device", "auto")
        device = ("cuda" if torch.cuda.is_available() else "cpu") if req_device == "auto" else req_device

        def _init(dev: str) -> Any:
            if engine == "multilingual":
                from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # type: ignore

                return ChatterboxMultilingualTTS.from_pretrained(device=dev)
            from chatterbox.tts_turbo import ChatterboxTurboTTS  # type: ignore

            return ChatterboxTurboTTS.from_pretrained(device=dev)

        t0 = time.perf_counter()
        try:
            self.model = _init(device)
            self.device = device
        except Exception as exc:
            if device != "cpu":
                logger.error("Failed to load Chatterbox on %s (%s); falling back to CPU", device, exc)
                self.model = _init("cpu")
                self.device = "cpu"
            else:
                raise
        self.engine = engine

        for voice_name, rel_path in (cfg.get("voices") or {}).items():
            ref = ROOT_DIR / rel_path
            if ref.exists():
                self.model.prepare_conditionals(str(ref))
                self.conds[voice_name] = self.model.conds
                logger.info("Cached voice conditionals for %r from %s", voice_name, ref)
            else:
                logger.warning("Reference clip missing for voice %r: %s", voice_name, ref)

        # Warm up with one short sentence
        try:
            if self.conds:
                first_voice = next(iter(self.conds))
                self.model.conds = self.conds[first_voice]
            self.model.generate("Ready.")
        except Exception as exc:
            logger.warning("Warmup generation skipped: %s", exc)
        self.warmup_sec = round(time.perf_counter() - t0, 3)


state = TTSEngineState()
app = FastAPI(title="EDITH TTS Server")


@app.on_event("startup")
async def on_startup() -> None:
    await asyncio.to_thread(state.load)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "engine": state.engine,
        "device": state.device,
        "voices": sorted(state.conds.keys()),
        "warmup_sec": state.warmup_sec,
    }


@app.post("/v1/audio/speech")
async def speech(req: SpeechRequest):
    if state.model is None:
        raise HTTPException(503, "TTS model not loaded")
    if state.conds and req.voice not in state.conds:
        raise HTTPException(400, f"unknown voice {req.voice!r}")

    t0 = time.perf_counter()
    async with state.lock:
        if req.voice in state.conds:
            state.model.conds = state.conds[req.voice]
        if state.engine == "multilingual":
            wav = await asyncio.to_thread(state.model.generate, req.input, language_id="en")
        else:
            wav = await asyncio.to_thread(state.model.generate, req.input)

    arr = wav.squeeze(0).cpu().numpy()
    pcm = (np.clip(arr, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    gen_sec = time.perf_counter() - t0
    audio_sec = len(pcm) / (2 * SAMPLE_RATE)
    rtf = gen_sec / audio_sec if audio_sec > 0 else 0.0
    logger.info(
        "TTS chars=%d audio=%.2fs gen=%.2fs rtf=%.2f",
        len(req.input),
        audio_sec,
        gen_sec,
        rtf,
    )

    if req.response_format == "wav":
        return Response(content=_pcm_to_wav(pcm), media_type="audio/wav")
    return Response(content=pcm, media_type="audio/pcm")
