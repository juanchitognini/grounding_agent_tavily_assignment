import asyncio
import os
from types import SimpleNamespace

import pytest

os.environ["LANGSMITH_TRACING"] = "false"

import grounding_agent as ga

ga.logger.disabled = True


class FakeLLM:
    def __init__(self, content=None, error=None):
        self.replies = list(content) if isinstance(content, list) else None
        self.content = content
        self.error = error
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        if self.replies is not None:
            return SimpleNamespace(content=self.replies.pop(0))
        return SimpleNamespace(content=self.content)


def make_state(query="test query", gate_decision=None):
    return {
        "query_text": query,
        "gate_decision": gate_decision,
        "speculated_answer": None,
        "search_results": None,
        "final_answer": None,
    }


def make_gate(
    needs_search, search_depth="basic", time_range=None, search_query=None, stakes="low"
):
    return {
        "needs_search": needs_search,
        "stakes": stakes,
        "search_depth": search_depth,
        "time_range": time_range,
        "search_query": search_query,
    }


def fake_tavily(response=None, error=None, responses=None):
    calls = {"param_history": []}

    class FakeTavily:
        def __init__(self, **params):
            calls["params"] = params
            calls["param_history"].append(params)

        def invoke(self, payload):
            calls["query"] = payload["query"]
            if error is not None:
                raise error
            if responses is not None:
                return responses[len(calls["param_history"]) - 1]
            return response

    return FakeTavily, calls


FALLBACK = ga.FALLBACK_GATE_DECISION.model_dump()
GOOD_JSON = (
    '{"needs_search": false, "stakes": "low", "search_depth": "basic",'
    ' "time_range": null, "search_query": null}'
)
GOOD_DECISION = {
    "needs_search": False,
    "stakes": "low",
    "search_depth": "basic",
    "time_range": None,
    "search_query": None,
}
TAVILY_RESPONSE = {
    "results": [
        {"title": "T1", "url": "https://a.com", "content": "C1", "score": 0.9},
        {"title": "T2", "url": "https://b.com", "content": "C2", "favicon": "x"},
    ]
}
TRIMMED_RESULTS = [
    {"title": "T1", "url": "https://a.com", "content": "C1"},
    {"title": "T2", "url": "https://b.com", "content": "C2"},
]


# classify parses a clean JSON reply into a validated gate_decision
def test_classify_happy_path(monkeypatch):
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=GOOD_JSON))
    result = ga.classify(make_state())
    assert result == {"gate_decision": GOOD_DECISION}


# classify still parses when the model wraps its JSON in markdown code fences
def test_classify_strips_code_fences(monkeypatch):
    fenced = f"```json\n{GOOD_JSON}\n```"
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=fenced))
    result = ga.classify(make_state())
    assert result == {"gate_decision": GOOD_DECISION}


# classify parses a concrete time_range value from the reply
def test_classify_parses_time_range(monkeypatch):
    reply = '{"needs_search": true, "stakes": "low", "search_depth": "basic", "time_range": "day"}'
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=reply))
    result = ga.classify(make_state())
    assert result["gate_decision"]["time_range"] == "day"


# classify defaults time_range to None when the reply omits the field
def test_classify_time_range_defaults_to_none(monkeypatch):
    reply = '{"needs_search": true, "stakes": "low", "search_depth": "basic"}'
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=reply))
    result = ga.classify(make_state())
    assert result["gate_decision"]["time_range"] is None


# classify injects the current UTC date into its system prompt in place
# of the {current_datetime} placeholder
def test_classify_injects_current_datetime(monkeypatch):
    fake = FakeLLM(content=GOOD_JSON)
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    ga.classify(make_state())
    system_prompt = fake.calls[0][0]["content"]
    today = ga.datetime.now(ga.timezone.utc).strftime("%Y-%m-%d")
    assert today in system_prompt
    assert "{current_datetime}" not in system_prompt


# classify parses a rewritten search_query from the reply
def test_classify_parses_search_query(monkeypatch):
    reply = (
        '{"needs_search": true, "stakes": "low", "search_depth": "basic",'
        ' "time_range": "day", "search_query": "Nebius stock price"}'
    )
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=reply))
    result = ga.classify(make_state())
    assert result["gate_decision"]["search_query"] == "Nebius stock price"


# classify defaults search_query to None when the reply omits the field
def test_classify_search_query_defaults_to_none(monkeypatch):
    reply = '{"needs_search": true, "stakes": "low", "search_depth": "basic"}'
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=reply))
    result = ga.classify(make_state())
    assert result["gate_decision"]["search_query"] is None


# classify returns the safe fallback decision (time_range None included)
# when the reply contains an invalid time_range value
def test_classify_falls_back_on_invalid_time_range(monkeypatch):
    reply = '{"needs_search": true, "stakes": "low", "search_depth": "basic", "time_range": "hour"}'
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content=reply))
    result = ga.classify(make_state())
    assert result == {"gate_decision": FALLBACK}


# classify returns the safe fallback decision when the reply is not valid JSON
def test_classify_falls_back_on_malformed_json(monkeypatch):
    monkeypatch.setattr(
        ga, "_chat_llm", lambda _: FakeLLM(content="not json at all")
    )
    result = ga.classify(make_state())
    assert result == {"gate_decision": FALLBACK}


# classify returns the safe fallback decision when the LLM call raises
def test_classify_falls_back_on_exception(monkeypatch):
    monkeypatch.setattr(
        ga, "_chat_llm", lambda _: FakeLLM(error=RuntimeError("api down"))
    )
    result = ga.classify(make_state())
    assert result == {"gate_decision": FALLBACK}


# speculate with no search needed writes the same answer to both
# speculated_answer and final_answer
def test_speculate_direct_writes_both_fields(monkeypatch):
    fake = FakeLLM(content="Paris is the capital of France.")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    result = ga.speculate(make_state(gate_decision=make_gate(False)))
    assert result == {
        "speculated_answer": "Paris is the capital of France.",
        "final_answer": "Paris is the capital of France.",
        "conversation_history": [
            {"query": "test query", "answer": "Paris is the capital of France."}
        ],
    }


# speculate with search needed writes the filler to speculated_answer only,
# leaving final_answer for response_builder
def test_speculate_filler_writes_speculated_only(monkeypatch):
    fake = FakeLLM(content="Let me check on that...")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    result = ga.speculate(make_state(gate_decision=make_gate(True)))
    assert result == {"speculated_answer": "Let me check on that..."}


# speculate injects the right length phrase into the filler prompt
# for each search_depth value
@pytest.mark.parametrize("depth", ["basic", "advanced"])
def test_speculate_filler_injects_length_for_depth(monkeypatch, depth):
    fake = FakeLLM(content="filler")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    ga.speculate(make_state(gate_decision=make_gate(True, search_depth=depth)))
    system_prompt = fake.calls[0][0]["content"]
    assert ga.FILLER_LENGTHS[depth] in system_prompt


# speculate's direct path degrades to the canned apology in both fields
# when the LLM call raises
def test_speculate_direct_falls_back_to_apology(monkeypatch):
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(error=RuntimeError("api down")))
    result = ga.speculate(make_state(gate_decision=make_gate(False)))
    assert result["speculated_answer"] == ga.DIRECT_ANSWER_FALLBACK
    assert result["final_answer"] == ga.DIRECT_ANSWER_FALLBACK


# speculate's filler path degrades to one of the pre-written fillers
# when the LLM call raises, and never sets final_answer
def test_speculate_filler_falls_back_to_canned_filler(monkeypatch):
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(error=RuntimeError("api down")))
    result = ga.speculate(make_state(gate_decision=make_gate(True)))
    assert result["speculated_answer"] in ga.FALLBACK_FILLERS
    assert "final_answer" not in result


# web_search sends the rewritten search_query to Tavily when it is set
def test_web_search_uses_search_query(monkeypatch):
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    gate = make_gate(True, search_query="Nebius stock price")
    ga.web_search(make_state(query="what's Nebius trading at?", gate_decision=gate))
    assert calls["query"] == "Nebius stock price"


# web_search falls back to the raw query_text when search_query is None or empty
@pytest.mark.parametrize("search_query", [None, ""])
def test_web_search_falls_back_to_query_text(monkeypatch, search_query):
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    gate = make_gate(True, search_query=search_query)
    ga.web_search(make_state(query="what's Nebius trading at?", gate_decision=gate))
    assert calls["query"] == "what's Nebius trading at?"


# web_search maps each search_depth to the right Tavily depth and max_results
@pytest.mark.parametrize(
    "depth,expected_depth,expected_max",
    [("basic", "basic", 5), ("advanced", "advanced", 5)],
)
def test_web_search_maps_depth_params(monkeypatch, depth, expected_depth, expected_max):
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    ga.web_search(make_state(gate_decision=make_gate(True, search_depth=depth)))
    assert calls["params"]["search_depth"] == expected_depth
    assert calls["params"]["max_results"] == expected_max


# web_search passes time_range through when set and omits it when None
def test_web_search_time_range_passthrough(monkeypatch):
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    ga.web_search(make_state(gate_decision=make_gate(True, time_range="week")))
    assert calls["params"]["time_range"] == "week"
    ga.web_search(make_state(gate_decision=make_gate(True, time_range=None)))
    assert "time_range" not in calls["params"]


# web_search includes the domain whitelist when configured and omits it when empty
def test_web_search_domain_whitelist(monkeypatch):
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    monkeypatch.setattr(ga, "TAVILY_DOMAIN_WHITELIST", ["reuters.com"])
    ga.web_search(make_state(gate_decision=make_gate(True)))
    assert calls["params"]["include_domains"] == ["reuters.com"]
    monkeypatch.setattr(ga, "TAVILY_DOMAIN_WHITELIST", [])
    ga.web_search(make_state(gate_decision=make_gate(True)))
    assert "include_domains" not in calls["params"]


# web_search keeps only title, url, and content from each Tavily result
def test_web_search_trims_results(monkeypatch):
    FakeTavily, _ = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True)))
    assert result == {"search_results": TRIMMED_RESULTS}


# web_search returns an empty result list when the Tavily call raises
def test_web_search_returns_empty_on_failure(monkeypatch):
    FakeTavily, _ = fake_tavily(error=RuntimeError("tavily down"))
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True)))
    assert result == {"search_results": []}


# web_search returns an empty result list when Tavily replies with an
# error string instead of a results dict
def test_web_search_returns_empty_on_string_response(monkeypatch):
    FakeTavily, _ = fake_tavily(response="rate limit exceeded")
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True)))
    assert result == {"search_results": []}


EMPTY_TAVILY_RESPONSE = {"results": []}


# web_search retries a zero-result time-scoped search once, dropping
# time_range and escalating to the advanced depth params
def test_web_search_retry_drops_time_range_and_escalates(monkeypatch):
    FakeTavily, calls = fake_tavily(responses=[EMPTY_TAVILY_RESPONSE, TAVILY_RESPONSE])
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True, time_range="day")))
    assert result == {"search_results": TRIMMED_RESULTS}
    assert len(calls["param_history"]) == 2
    assert calls["param_history"][0]["time_range"] == "day"
    retry = calls["param_history"][1]
    assert "time_range" not in retry
    assert retry["search_depth"] == "advanced"
    assert retry["max_results"] == ga.SEARCH_DEPTH_PARAMS["advanced"]["max_results"]


# web_search retries an untimed basic search by escalating it to advanced
def test_web_search_retry_escalates_untimed_basic_search(monkeypatch):
    FakeTavily, calls = fake_tavily(responses=[EMPTY_TAVILY_RESPONSE, TAVILY_RESPONSE])
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True)))
    assert result == {"search_results": TRIMMED_RESULTS}
    assert len(calls["param_history"]) == 2
    assert calls["param_history"][1]["search_depth"] == "advanced"


# web_search does not retry when the failed search was already advanced
# with no time_range - there is nothing left to escalate
def test_web_search_no_retry_when_nothing_to_escalate(monkeypatch):
    FakeTavily, calls = fake_tavily(responses=[EMPTY_TAVILY_RESPONSE, TAVILY_RESPONSE])
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(
        make_state(gate_decision=make_gate(True, search_depth="advanced"))
    )
    assert result == {"search_results": []}
    assert len(calls["param_history"]) == 1


# web_search treats langchain_tavily's "no results" message string as zero
# results, so the time_range retry still fires instead of erroring out
def test_web_search_retries_on_no_results_string(monkeypatch):
    no_results = (
        "No search results found for 'where is the Mona Lisa located today'."
        " Suggestions: Try a more detailed search using 'advanced' search_depth."
    )
    FakeTavily, calls = fake_tavily(responses=[no_results, TAVILY_RESPONSE])
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True, time_range="day")))
    assert result == {"search_results": TRIMMED_RESULTS}
    assert len(calls["param_history"]) == 2
    assert "time_range" not in calls["param_history"][1]


# web_search retries only once even when the retry also returns zero results
def test_web_search_retries_only_once(monkeypatch):
    FakeTavily, calls = fake_tavily(
        responses=[EMPTY_TAVILY_RESPONSE, EMPTY_TAVILY_RESPONSE]
    )
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    result = ga.web_search(make_state(gate_decision=make_gate(True, time_range="day")))
    assert result == {"search_results": []}
    assert len(calls["param_history"]) == 2


def make_search_state(results):
    state = make_state(gate_decision=make_gate(True))
    state["speculated_answer"] = "Checking on that..."
    state["search_results"] = results
    return state


# response_builder writes the LLM's grounded answer to final_answer
def test_response_builder_happy_path(monkeypatch):
    fake = FakeLLM(content="According to A, yes.")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    result = ga.response_builder(make_search_state(TRIMMED_RESULTS))
    assert result["final_answer"] == "According to A, yes."
    assert result["conversation_history"] == [
        {"query": "test query", "answer": "According to A, yes."}
    ]


# response_builder sends the query, the spoken filler, and every result's
# title, url, and content to the LLM
def test_response_builder_context_assembly(monkeypatch):
    fake = FakeLLM(content="answer")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    ga.response_builder(make_search_state(TRIMMED_RESULTS))
    user_message = fake.calls[0][1]["content"]
    assert "test query" in user_message
    assert "Checking on that..." in user_message
    for r in TRIMMED_RESULTS:
        assert r["title"] in user_message
        assert r["url"] in user_message
        assert r["content"] in user_message


# response_builder returns the canned no-result response without calling
# the LLM at all when search_results is empty
def test_response_builder_empty_results_short_circuit(monkeypatch):
    fake = FakeLLM(content="should never be used")
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    result = ga.response_builder(make_search_state([]))
    assert result["final_answer"] == ga.NO_RESULT_RESPONSE
    assert fake.calls == []


# response_builder degrades to the canned no-result response when the LLM raises
def test_response_builder_falls_back_on_exception(monkeypatch):
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(error=RuntimeError("api down")))
    result = ga.response_builder(make_search_state(TRIMMED_RESULTS))
    assert result["final_answer"] == ga.NO_RESULT_RESPONSE


CLASSIFY_TRUE_JSON = (
    '{"needs_search": true, "stakes": "low", "search_depth": "basic",'
    ' "time_range": "day", "search_query": "rewritten query"}'
)


# the compiled graph ends after speculate when no search is needed:
# both answer fields set, search nodes never run
def test_graph_no_search_path(monkeypatch):
    fake = FakeLLM(content=[GOOD_JSON, "Direct answer."])
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    out = ga.GRAPH.invoke(make_state(), {"configurable": {"thread_id": "t-no-search"}})
    assert out["speculated_answer"] == "Direct answer."
    assert out["final_answer"] == "Direct answer."
    assert out["search_results"] is None


# the compiled graph routes through web_search and response_builder when
# search is needed, using the rewritten search_query
def test_graph_search_path(monkeypatch):
    fake = FakeLLM(content=[CLASSIFY_TRUE_JSON, "Filler...", "Grounded answer."])
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    out = ga.GRAPH.invoke(make_state(), {"configurable": {"thread_id": "t-search"}})
    assert out["speculated_answer"] == "Filler..."
    assert out["search_results"] == TRIMMED_RESULTS
    assert out["final_answer"] == "Grounded answer."
    assert calls["query"] == "rewritten query"


def collect_events(query):
    async def _run():
        return [event async for event in ga.handle(query)]

    return asyncio.run(_run())


# handle yields a single immediate event on the no-search path
def test_handle_yields_immediate_only(monkeypatch):
    fake = FakeLLM(content=[GOOD_JSON, "Direct answer."])
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    events = collect_events("test query")
    assert events == [{"kind": "immediate", "text": "Direct answer."}]


# handle yields an immediate event then a grounded event on the search path
def test_handle_yields_immediate_then_grounded(monkeypatch):
    fake = FakeLLM(content=[CLASSIFY_TRUE_JSON, "Filler...", "Grounded answer."])
    FakeTavily, _ = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    events = collect_events("test query")
    assert events == [
        {"kind": "immediate", "text": "Filler..."},
        {"kind": "grounded", "text": "Grounded answer."},
    ]


# with FORCE_SEARCH_ON_HIGH_STAKES enabled, a high-stakes query the classifier
# deemed answerable from memory is routed through web_search anyway, and
# speculate produces a filler instead of a direct answer
def test_force_search_on_high_stakes(monkeypatch):
    monkeypatch.setattr(ga, "FORCE_SEARCH_ON_HIGH_STAKES", True)
    classify_reply = (
        '{"needs_search": false, "stakes": "high", "search_depth": "basic",'
        ' "time_range": null, "search_query": null}'
    )
    fake = FakeLLM(content=[classify_reply, "Filler...", "Grounded answer."])
    FakeTavily, calls = fake_tavily(response=TAVILY_RESPONSE)
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    events = collect_events("what number do I call for poison control?")
    assert events == [
        {"kind": "immediate", "text": "Filler..."},
        {"kind": "grounded", "text": "Grounded answer."},
    ]
    assert calls["query"] == "what number do I call for poison control?"


# handle yields a status event between immediate and grounded when the
# time-scoped search comes up empty and web_search retries
def test_handle_yields_status_on_retry(monkeypatch):
    fake = FakeLLM(content=[CLASSIFY_TRUE_JSON, "Filler...", "Grounded answer."])
    FakeTavily, _ = fake_tavily(responses=[EMPTY_TAVILY_RESPONSE, TAVILY_RESPONSE])
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    monkeypatch.setattr(ga, "TavilySearch", FakeTavily)
    events = collect_events("test query")
    assert events == [
        {"kind": "immediate", "text": "Filler..."},
        {"kind": "status", "text": ga.SEARCH_RETRY_STATUS},
        {"kind": "grounded", "text": "Grounded answer."},
    ]


# conversation_history keeps only the five most recent turns after a new
# turn is appended
def test_history_appended_and_capped(monkeypatch):
    monkeypatch.setattr(ga, "_chat_llm", lambda _: FakeLLM(content="Answer six."))
    state = make_state(gate_decision=make_gate(False))
    state["conversation_history"] = [
        {"query": f"q{i}", "answer": f"a{i}"} for i in range(5)
    ]
    result = ga.speculate(state)
    history = result["conversation_history"]
    assert len(history) == 5
    assert history[0] == {"query": "q1", "answer": "a1"}
    assert history[-1] == {"query": "test query", "answer": "Answer six."}


# classify sends the earlier conversation to the LLM ahead of the query so
# follow-up references can be resolved
def test_classify_receives_history(monkeypatch):
    fake = FakeLLM(content=GOOD_JSON)
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    state = make_state(query="where was he born?")
    state["conversation_history"] = [
        {"query": "who wrote it?", "answer": "Gabriel Garcia Marquez wrote it."}
    ]
    ga.classify(state)
    user_message = fake.calls[0][1]["content"]
    assert "Earlier conversation:" in user_message
    assert "Gabriel Garcia Marquez" in user_message
    assert "Query: where was he born?" in user_message


# each thread_id keeps its own conversation history: a thread accumulates
# its turns while another thread never sees them
def test_thread_isolation(monkeypatch):
    fake = FakeLLM(
        content=[GOOD_JSON, "Answer A1.", GOOD_JSON, "Answer A2.", GOOD_JSON, "Answer B1."]
    )
    monkeypatch.setattr(ga, "_chat_llm", lambda _: fake)
    config_a = {"configurable": {"thread_id": "iso-thread-a"}}
    config_b = {"configurable": {"thread_id": "iso-thread-b"}}
    ga.GRAPH.invoke(make_state("query A1"), config_a)
    out_a = ga.GRAPH.invoke(make_state("query A2"), config_a)
    out_b = ga.GRAPH.invoke(make_state("query B1"), config_b)
    assert out_a["conversation_history"] == [
        {"query": "query A1", "answer": "Answer A1."},
        {"query": "query A2", "answer": "Answer A2."},
    ]
    assert out_b["conversation_history"] == [
        {"query": "query B1", "answer": "Answer B1."}
    ]
