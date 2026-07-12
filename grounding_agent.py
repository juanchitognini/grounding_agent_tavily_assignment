import logging
import random
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional, TypedDict
from uuid import uuid4

from dotenv import load_dotenv
from langchain_nebius import ChatNebius
from langchain_tavily import TavilySearch
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langsmith import get_current_run_tree
from pydantic import BaseModel

from config import FORCE_SEARCH_ON_HIGH_STAKES, TAVILY_DOMAIN_WHITELIST
from prompts import (
    CLASSIFY_PROMPT,
    DIRECT_ANSWER_FALLBACK,
    DIRECT_ANSWER_PROMPT,
    FALLBACK_FILLERS,
    FILLER_LENGTHS,
    FILLER_PROMPT,
    NO_RESULT_RESPONSE,
    RESPONSE_BUILDER_PROMPT,
    RESPONSE_CONTEXT_TEMPLATE,
    SEARCH_RETRY_STATUS,
)

load_dotenv()

# Observability helpers


def _trace_metadata(key, value):
    run = get_current_run_tree()
    if run is not None:
        run.extra.setdefault("metadata", {})[key] = value


def _trace_tag(tag):
    run = get_current_run_tree()
    if run is not None:
        run.tags = (run.tags or []) + [tag]


def _trace_fallback(reason):
    _trace_tag("fallback")
    _trace_metadata("fallback_reason", reason)


def _emit_status(text):
    try:
        writer = get_stream_writer()
    except Exception:
        return
    writer({"kind": "status", "text": text})


logger = logging.getLogger("grounding_agent")
logger.setLevel(logging.WARNING)
_file_handler = logging.FileHandler(Path(__file__).with_name("grounding_agent.log"))
_file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_file_handler)


# AgentState


class AgentState(TypedDict):
    query_text: str
    gate_decision: Optional[dict]
    speculated_answer: Optional[str]
    search_results: Optional[list[dict]]
    final_answer: Optional[str]
    conversation_history: Optional[list[dict]]


HISTORY_TURNS = 5


def _history_block(history: list[dict]) -> str:
    if not history:
        return ""
    lines = "\n".join(f"User: {t['query']}\nAssistant: {t['answer']}" for t in history)
    return f"Earlier conversation:\n{lines}\n\n"


def _with_history(query: str, history: list[dict]) -> str:
    if not history:
        return query
    return f"{_history_block(history)}Query: {query}"


def _append_history(history: list[dict], query: str, answer: str) -> list[dict]:
    return (list(history) + [{"query": query, "answer": answer}])[-HISTORY_TURNS:]


# Nodes

## classify()


class GateDecision(BaseModel):
    needs_search: bool
    stakes: Literal["low", "high"]
    search_depth: Literal["basic", "advanced"]
    time_range: Optional[Literal["day", "week", "month", "year"]] = None
    search_query: Optional[str] = None


CLASSIFY_MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
FILLER_MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
DIRECT_ANSWER_MODEL = "Qwen/Qwen3-235B-A22B-Instruct-2507"
RESPONSE_MODEL = "Qwen/Qwen3-235B-A22B-Instruct-2507"


@lru_cache
def _chat_llm(model: str):
    return ChatNebius(model=model, timeout=30)


def _chat(system_prompt: str, query: str, model: str) -> str:
    reply = _chat_llm(model).invoke(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ]
    )
    return reply.content.strip()


FALLBACK_GATE_DECISION = GateDecision(
    needs_search=True,
    stakes="high",
    search_depth="basic",
    time_range=None,
    search_query=None,
)


def classify(state: AgentState) -> dict:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC (%A)")
    prompt = CLASSIFY_PROMPT.replace("{current_datetime}", now)
    history = state.get("conversation_history") or []
    try:
        reply = _chat(prompt, _with_history(state["query_text"], history), CLASSIFY_MODEL)
        text = reply.removeprefix("```json").removesuffix("```").strip()
        decision = GateDecision.model_validate_json(text)
    except Exception as exc:
        logger.warning(
            "classify: fallback gate decision for %r: %s", state["query_text"], exc
        )
        _trace_fallback(f"classify: {exc}")
        decision = FALLBACK_GATE_DECISION
    return {"gate_decision": decision.model_dump()}

## speculate()


def _should_search(decision: dict) -> bool:
    if decision["needs_search"]:
        return True
    return FORCE_SEARCH_ON_HIGH_STAKES and decision["stakes"] == "high"


def speculate(state: AgentState) -> dict:
    decision = state["gate_decision"]
    history = state.get("conversation_history") or []
    if not _should_search(decision):
        try:
            answer = _chat(
                DIRECT_ANSWER_PROMPT,
                _with_history(state["query_text"], history),
                DIRECT_ANSWER_MODEL,
            )
        except Exception as exc:
            logger.warning(
                "speculate: direct answer failed for %r, using canned apology: %s",
                state["query_text"],
                exc,
            )
            _trace_fallback(f"direct answer: {exc}")
            answer = DIRECT_ANSWER_FALLBACK
        return {
            "speculated_answer": answer,
            "final_answer": answer,
            "conversation_history": _append_history(
                history, state["query_text"], answer
            ),
        }
    filler_length = FILLER_LENGTHS[decision["search_depth"]]
    try:
        filler = _chat(
            FILLER_PROMPT.format(filler_length=filler_length),
            state["query_text"],
            FILLER_MODEL,
        )
    except Exception as exc:
        logger.warning(
            "speculate: filler failed for %r, using canned filler: %s",
            state["query_text"],
            exc,
        )
        _trace_fallback(f"filler: {exc}")
        filler = random.choice(FALLBACK_FILLERS)
    return {"speculated_answer": filler}

## web_search()


SEARCH_DEPTH_PARAMS = {
    "basic": {"search_depth": "basic", "max_results": 5},
    "advanced": {"search_depth": "advanced", "max_results": 5},
}


def _run_search(params: dict, query: str) -> list[dict]:
    response = TavilySearch(**params).invoke({"query": query})
    if isinstance(response, str) and response.startswith("No search results found"):
        return []
    if not isinstance(response, dict):
        raise RuntimeError(f"tavily error response: {str(response)[:300]}")
    return [
        {"title": r["title"], "url": r["url"], "content": r["content"]}
        for r in response["results"]
    ]


def web_search(state: AgentState) -> dict:
    decision = state["gate_decision"]
    params = dict(SEARCH_DEPTH_PARAMS[decision["search_depth"]])
    if decision["time_range"] is not None:
        params["time_range"] = decision["time_range"]
    if TAVILY_DOMAIN_WHITELIST:
        params["include_domains"] = TAVILY_DOMAIN_WHITELIST
    query = decision["search_query"] or state["query_text"]
    _trace_metadata("tavily_params", params)
    try:
        results = _run_search(params, query)
        if not results:
            retry_params = {k: v for k, v in params.items() if k != "time_range"}
            retry_params.update(SEARCH_DEPTH_PARAMS["advanced"])
            if retry_params != params:
                logger.warning(
                    "web_search: 0 results for %r with params %s, retrying with %s",
                    query,
                    params,
                    retry_params,
                )
                _trace_tag("retry")
                _trace_metadata("tavily_retry_params", retry_params)
                _emit_status(SEARCH_RETRY_STATUS)
                results = _run_search(retry_params, query)
        if not results:
            logger.warning(
                "web_search: 0 results for %r with params %s", query, params
            )
            _trace_fallback("0 results")
    except Exception as exc:
        logger.warning(
            "web_search: failed for %r with params %s: %s", query, params, exc
        )
        _trace_fallback(f"web_search: {exc}")
        results = []
    return {"search_results": results}

## response_builder()


def _format_results(results: list[dict]) -> str:
    return "\n\n".join(
        f"Title: {r['title']}\nURL: {r['url']}\nContent: {r['content']}"
        for r in results
    )


def response_builder(state: AgentState) -> dict:
    history = state.get("conversation_history") or []
    results = state["search_results"]
    if not results:
        logger.warning(
            "response_builder: no search results for %r, using canned response",
            state["query_text"],
        )
        _trace_fallback("no search results")
        answer = NO_RESULT_RESPONSE
    else:
        context = _history_block(history) + RESPONSE_CONTEXT_TEMPLATE.format(
            query_text=state["query_text"],
            speculated_answer=state["speculated_answer"],
            search_results=_format_results(results),
        )
        try:
            answer = _chat(RESPONSE_BUILDER_PROMPT, context, RESPONSE_MODEL)
        except Exception as exc:
            logger.warning(
                "response_builder: failed for %r, using canned response: %s",
                state["query_text"],
                exc,
            )
            _trace_fallback(f"response_builder: {exc}")
            answer = NO_RESULT_RESPONSE
    return {
        "final_answer": answer,
        "conversation_history": _append_history(history, state["query_text"], answer),
    }

# Graph


def _needs_search(state: AgentState) -> bool:
    return _should_search(state["gate_decision"])


def _build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("classify", classify)
    graph.add_node("speculate", speculate)
    graph.add_node("web_search", web_search)
    graph.add_node("response_builder", response_builder)
    graph.add_edge(START, "classify")
    graph.add_edge("classify", "speculate")
    graph.add_conditional_edges(
        "speculate", _needs_search, {True: "web_search", False: END}
    )
    graph.add_edge("web_search", "response_builder")
    graph.add_edge("response_builder", END)
    return graph.compile(checkpointer=MemorySaver())


GRAPH = _build_graph()

# handle()

async def handle(query: str, thread_id: Optional[str] = None):
    config = {"configurable": {"thread_id": thread_id or uuid4().hex}}
    state = {
        "query_text": query,
        "gate_decision": None,
        "speculated_answer": None,
        "search_results": None,
        "final_answer": None,
    }
    async for mode, chunk in GRAPH.astream(
        state, config, stream_mode=["updates", "custom"]
    ):
        if mode == "custom":
            yield chunk
            continue
        if "speculate" in chunk:
            yield {"kind": "immediate", "text": chunk["speculate"]["speculated_answer"]}
        if "response_builder" in chunk:
            yield {"kind": "grounded", "text": chunk["response_builder"]["final_answer"]}