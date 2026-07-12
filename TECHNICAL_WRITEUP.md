# Grounding Layer for Real-Time Conversational Agents with Tavily

## The problem

Incorporating web search into a real-time conversational agent introduces seconds of latency, and in conversation that latency manifests as dead air. The exchange feels unnatural, the user wonders if they were heard, and the experience quickly degrades into frustration. This forces an ugly tradeoff onto anyone building these agents: accept the silence in exchange for reliable, grounded answers, or keep the conversation natural by searching shallowly (or not at all) and sacrifice groundedness. One ruins the conversation, the other ruins the answer.

My background is in conversational voice agents. I work on the speech-to-text input side of a production system, and through my team's day to day problems I have become familiar with the edge cases that real-time voice systems face. Everything downstream of STT is new territory for me, so I took this assignment as the opportunity to build that downstream piece. I ended up creating a grounding layer, architected to hide the latency of a reliable, well grounded web search behind conversational filler.

## What I built

A grounding layer for real-time conversational agents. Per query, a classifier node decides whether it is safe to answer instantly from the LLM's own knowledge or whether the answer should be grounded with a live Tavily web search first. On the search path, the layer immediately produces a short filler response related to the user's query. Meanwhile, the web search runs in the background, and the grounded, source-attributed answer is delivered as a natural continuation of the filler. The search latency doesn't go away, it gets covered by natural conversation. The layer is plug and play with any kind of interface: it exposes one streaming entry point that any frontend, be it chat, voice, or anything conversational, can consume.

The layer is a single LangGraph with four nodes:

```
query
  |
  v
classify         one LLM call, produces the gate decision
  |
  v
speculate        direct answer OR filler
  |
  |-- no search needed --> END  (the speculation is the answer)
  |
  '-- search needed
        |
        v
    web_search          Tavily, params from the gate decision
        |
        v
    response_builder    grounded, source-attributed answer
        |
        v
       END
```

- **classify**: one small-model LLM call producing the gate decision: whether to search, the stakes of a wrong answer, the search depth, the time window results should come from, and the query rewritten for a search engine.
- **speculate**: answers directly from model knowledge on the no-search path, or produces the filler on the search path. The filler may react to the query but is forbidden from asserting anything volatile that the training data could be outdated on.
- **web_search**: calls Tavily with the gate's parameters plus a configurable domain whitelist. On zero results it retries once with the time filter dropped and depth escalated, emitting a status update so the user knows why the answer is taking longer.
- **response_builder**: composes the final answer only from the returned sources, names at least one source, attributes disagreements rather than picking a winner, and says "I couldn't find it" honestly when the results don't contain the answer.

`handle(query, thread_id)` is the public interface: an async generator yielding an **immediate** event the moment speculation completes (while the search is still running), an optional **status** event if the search needs a retry, and a **grounded** event when the verified answer is ready. Consumers render the events in their medium, text or audio or anything else, and need no knowledge of the graph behind it. The layer also keeps conversation memory, capped at the last five turns, so follow-up questions resolve naturally.

The repository includes `chat.py`, a terminal consumer with per-event timestamps and the primary way to run and evaluate the layer. There is also a FastRTC speech-to-speech consumer in `examples/` that I built to validate the layer with a real voice interface. The local STT/TTS models' latency and the bare-bones FastRTC setup dominate that experience, so it is there to try voice out, not the primary way to see the value of the project.

## Design decisions

The main design decision is having one gate at the beginning that decides everything about the turn based on the query at hand: whether to search, how deep, and with what parameters. `FORCE_SEARCH_ON_HIGH_STAKES` lets a deployment that can't afford wrong answers from memory, like a bank's voice agent, force verification whenever the classifier deems a query high stakes.

I started with Kimi-K2.6 for everything until the whole thing was built out, then realized how much latency it was producing and that it was not the right model for the job. I created a benchmark measuring output quality and latency across an array of Nebius-hosted models and settled on the following split per LLM call:

| Call site | Model | Why |
|---|---|---|
| classify | Qwen3-30B-A3B | speed, it gates every turn |
| filler | Qwen3-30B-A3B | speed, zero knowledge burden |
| direct answer | Qwen3-235B-A22B | knowledge, it is the final answer |
| response_builder | Qwen3-235B-A22B | synthesis quality over sources |

Qwen3 gave the best combination of latency and quality. The smaller 30B handles the calls where speed matters, and the 235B handles the calls whose words reach the user. First conversational output went from 4.7s to about 1.5s median.

I also benchmarked Tavily's search itself and found that max_results costs almost nothing at the search step (the real cost lands on the response_builder's context size), while switching from basic to advanced depth is the true latency cliff. That benchmark is what settled the two search tiers in the gate decision.

Every node has an explicit failure fallback. If classification fails, the fallback is search with high stakes, never assert from memory. If Tavily fails or returns nothing, the user is told so, never an invented answer. The domain whitelist makes answers more reliable for verticals concerned with a narrow set of sources (for example, a health conversational agent restricted to medical publications only).

## What testing and tracing changed

The system is LangSmith-traced end to end: each node's inputs, outputs, and timings, the exact Tavily parameters sent, and a fallback tag with a reason on any degraded turn. A warnings-only log covers the same offline. The observability paid for itself immediately: it surfaced an intermittent "no results" failure that had survived three debugging rounds (the langchain-tavily wrapper returns a suggestion string rather than an empty dict when a search finds nothing, which strict parsing treated as an error, silently bypassing the retry), and watching the Tavily params across failing turns is what produced the classify rule separating live facts from news.

![Trace of a search-path turn: four nodes, timings, per-node models](docs/trace-tree.png)

![The gate's parameters arriving at the Tavily call](docs/web-search-metadata.png)

## Latency

Against the starter agent, same 10 queries, 3 runs each:

| metric | mean | p50 | p95 | max |
|---|---|---|---|---|
| grounding layer: first conversational output | 1.71s | 1.50s | 3.32s | 4.15s |
| grounding layer: grounded final answer | 3.52s | 3.36s | 7.06s | 7.69s |
| starter: final answer (its first output of any kind) | 17.39s | 11.09s | 41.93s | 120.00s |

The main difference is the silence gap. The starter produces nothing conversational until its final answer: a median of 11 seconds of dead air on search queries, and a 2 minute worst case where its agent loop kept re-searching. The grounding layer breaks silence at 1.5s median, always. The raw benchmark scripts and results are in the `benchmarks/` folder.

## Value

For anyone shipping a real-time conversational product on top of web search, this layer converts retrieval latency that can't be removed into conversation that can be controlled, while guaranteeing that everything asserted after a search is attributable to sources the deployment chose to trust, and that when those sources don't contain the answer, the agent says so instead of hallucinating one.

Tavily names sub-second responsiveness as the point where voice interfaces break. This is the application-layer complement to that: the piece that decides when to search, how deeply, and what the user hears while it happens.
