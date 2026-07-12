# Experimental testing voice interface - NOT a deliverable.
#
# Validates the grounding layer in a full speech-to-speech loop: STT on the
# user's turn -> handle() -> TTS on each event as it arrives, so the filler
# is already speaking while the web search is still running.
#
# Requires fastrtc[vad,stt,tts], which downloads local STT/TTS models on
# first run and is deliberately not part of requirements.txt.
#
# Disclaimer: the STT/TTS models' latency plus this bare-bones FastRTC setup
# dominates the experience. chat.py is the better demo interface to try out
# the grounding layer.

import asyncio
import queue
import sys
import threading
import uuid
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

GROUNDING_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GROUNDING_DIR))
load_dotenv(GROUNDING_DIR / ".env")

from fastrtc import ReplyOnPause, Stream, get_stt_model, get_tts_model

from grounding_agent import handle

stt = get_stt_model()
tts = get_tts_model()

THREAD_ID = uuid.uuid4().hex


def stream_events(query):
    events = queue.Queue()

    def run():
        async def consume():
            async for event in handle(query, THREAD_ID):
                events.put(event)

        try:
            asyncio.run(consume())
        finally:
            events.put(None)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    while (event := events.get()) is not None:
        yield event
    thread.join()


GROUNDED_LEAD_SILENCE_S = 0.3


def _silence_like(chunk, seconds):
    sample_rate, samples = chunk
    shape = samples.shape[:-1] + (int(sample_rate * seconds),)
    return sample_rate, np.zeros(shape, dtype=samples.dtype)


def handler(audio):
    query = stt.stt(audio)
    for event in stream_events(query):
        chunks = tts.stream_tts_sync(event["text"])
        if event["kind"] == "grounded":
            first = next(chunks, None)
            if first is not None:
                yield _silence_like(first, GROUNDED_LEAD_SILENCE_S)
                yield first
        yield from chunks


if __name__ == "__main__":
    stream = Stream(handler=ReplyOnPause(handler), modality="audio", mode="send-receive")
    stream.ui.launch()
