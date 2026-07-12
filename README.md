# Grounding Layer for Real-Time Conversational Agents with Tavily

A LangGraph pipeline that decides, per query, whether an agent can answer instantly from the LLM's knowledge or needs a web search first — and masks the search latency with a spoken filler so the conversation never goes silent.

## How it works

Every query runs through a four-node graph: `classify` makes one fast LLM call that gates the query (does it need a search, how deep, over what time window, with a search-optimized rewrite), then `speculate` responds immediately — with the final answer when no search is needed, or with a short filler that acknowledges the topic while `web_search` (Tavily) runs behind it, after which `response_builder` composes the grounded answer from the results as a natural continuation of the filler. The whole thing plugs into any interface through `handle(query, thread_id)`, an async generator with a small event contract: an `immediate` event first (the direct answer or the filler), an optional `status` event if the search needs a retry ("this is taking a little longer..."), and a `grounded` event with the final answer whenever a search was involved. Conversation memory is kept per `thread_id`, so follow-ups like "and how about AMD?" resolve against earlier turns.

## Sample transcript

A session in `chat.py` — timestamps are seconds from submitting the query. Instant answers arrive alone; searched answers arrive as a filler first, then the grounded result. Note the last query resolving "and how about AMD?" from the conversation:

```text
> hey how's it going?
   2.36s [instant]   Going well, thanks for asking! How can I help you today?

> what's Nvidia trading at right now?
   3.81s [instant]   Nvidia, huh? Let me pull up the latest stock price for you right now...
   6.13s [grounded]  According to CNBC, Nvidia is trading at $204.12 right now, up 3.65% with a gain of 7.19.

> and how about AMD?
   2.43s [instant]   AMD's latest developments — let me check the most current updates for you.
   4.55s [grounded]  According to eToro, AMD is trading at $546.72, up 5.67% over the last 24 hours.
```

## Quickstart

```bash
git clone https://github.com/juanchitognini/grounding_agent_tavily_assignment.git
cd grounding_agent_tavily_assignment
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in your keys
python chat.py
```

API keys go in `.env`:

- `TAVILY_API_KEY` — create one at https://app.tavily.com
- `NEBIUS_API_KEY` — create one at https://tokenfactory.nebius.com
- `LANGSMITH_API_KEY` — optional, for tracing: https://smith.langchain.com

Unit tests need nothing beyond the same install (no API keys, no network — all LLM and Tavily calls are faked):

```bash
pytest test_grounding_agent.py
```

## Configuration

- `TAVILY_DOMAIN_WHITELIST` (config.py) — restricts every web search to the listed domains; leave empty to search the whole web.
- `FORCE_SEARCH_ON_HIGH_STAKES` (config.py) — when `True`, queries classified as high-stakes are verified with a web search even if they were answerable from memory; for deployments that can't afford a wrong answer.
- `LANGSMITH_TRACING` (.env) — set to `true` to trace every query in LangSmith (full node path, timings, Tavily params, fallbacks tagged) under `LANGSMITH_PROJECT`; set to `false` or remove it to turn tracing off.

## Repo layout

- `grounding_agent.py` — the grounding layer: state, the four nodes, the graph, and `handle()`.
- `prompts.py` — every prompt and canned response the nodes use.
- `config.py` — deployment knobs: domain whitelist and the high-stakes search policy.
- `chat.py` — minimal terminal interface: type a query, watch the events arrive with timestamps.
- `test_grounding_agent.py` — the unit test suite, fully offline.
- `benchmarks/` — latency and quality benchmarks used to tune the depth tiers and model choices.
- `examples/voice.py` — experimental speech-to-speech interface over FastRTC (needs its own env with fastrtc[vad,stt,tts]); `chat.py` is the better demo.

## More

- [TECHNICAL_WRITEUP.md](TECHNICAL_WRITEUP.md) — approach, design decisions, benchmarks
- [BUILD_RECORD.md](BUILD_RECORD.md) — how this was built (Claude Code session)
