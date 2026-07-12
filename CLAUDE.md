# CLAUDE.md

## Project

We are building the **grounding layer** for real-time voice and non-voice agents.

A web search can create a few seconds of silence, which makes a conversation with a real-time agent unnatural. The agent decides **per query** whether it is safe to answer instantly from the LLM's knowledge or whether it needs a web search first. To mask web search latency, it starts a filler response until the web search returns, then continues with the grounded result.

## Stack

- **LangGraph** and **LangChain** for orchestration
- **ChatNebius** as the LLM
- **langchain-tavily** for web search
- Configurable **whitelist of domains** for Tavily

## Architecture

- `AgentState` is the shared state for every node.
- Four nodes: `classify`, `speculate`, `web_search`, `response_builder`.
- Wiring: `classify -> speculate -> (conditional)`
  - **A)** If no search is needed, `speculate` returns the output.
  - **B)** If search IS needed: `-> web_search -> response_builder`.
- `handle(query)` is the method that plugs the grounding layer into an interface. It is an **async generator** that yields events: an immediate speculation or filler first, followed by a grounded event from the web search if required.

## Working rules

- Consistent, small, readable code with minimal dependencies.
- Build **one node at a time**. Always confirm before implementing anything; we check the code logic before confirming to keep it.
- Write unit tests for each step implemented. Workflow: **build -> review -> test -> iterate**.
- Do not add features that were not asked for.
- Do not build any interfaces unless explicitly requested — we are building the grounding layer only, for now.
- If deviating from this plan seems necessary, ask first.
- Explain every implemented line through chat, not code comments. Keep scripts free of comment clutter — the code should be readable and not overwhelming on its own.
