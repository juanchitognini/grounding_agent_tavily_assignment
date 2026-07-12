import json
import statistics
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from langchain_tavily import TavilySearch

QUERIES = [
    "current gold price",
    "USD to Japanese yen exchange rate",
    "NYC L train service status",
    "Federal Reserve rate decision latest news",
    "most World Cup goals all time record",
    "best home espresso machines 2026 comparison",
    "Champions League final winner 2026",
    "current weather in Buenos Aires",
    "Nvidia stock price",
    "Villa Ocampo restoration San Isidro news",
]

CONFIGS = [("basic", 3), ("basic", 5), ("advanced", 5), ("advanced", 7)]

DUMP_FILE = Path(__file__).with_name("tavily_benchmark_results.jsonl")


def domain(url: str) -> str:
    return urlparse(url).netloc.removeprefix("www.")


def main():
    runs = []
    for depth, max_results in CONFIGS:
        config = f"{depth}/{max_results}"
        tool = TavilySearch(search_depth=depth, max_results=max_results)
        for query in QUERIES:
            start = time.monotonic()
            results, error = [], None
            try:
                response = tool.invoke({"query": query})
                if isinstance(response, dict):
                    results = response["results"]
                else:
                    error = str(response)[:200]
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:200]}"
            latency = time.monotonic() - start
            runs.append(
                {
                    "config": config,
                    "query": query,
                    "latency_s": round(latency, 2),
                    "num_results": len(results),
                    "domains": sorted({domain(r["url"]) for r in results}),
                    "error": error,
                    "results": [
                        {"title": r["title"], "content": r["content"]}
                        for r in results
                    ],
                }
            )
            status = f"{len(results)} results" if not error else f"ERROR: {error[:60]}"
            print(f"[{config:11}] {latency:5.2f}s  {status:14} {query!r}")

    with DUMP_FILE.open("w") as f:
        for run in runs:
            f.write(json.dumps(run) + "\n")

    print(f"\nfull titles + content dumped to {DUMP_FILE.name}\n")
    header = (
        f"{'config':13} {'avg lat':>8} {'min':>6} {'max':>6}"
        f" {'avg results':>12} {'avg domains':>12} {'errors':>7}"
    )
    print(header)
    print("-" * len(header))
    for depth, max_results in CONFIGS:
        config = f"{depth}/{max_results}"
        rows = [r for r in runs if r["config"] == config]
        ok = [r for r in rows if not r["error"]]
        lats = [r["latency_s"] for r in ok]
        print(
            f"{config:13} {statistics.mean(lats):7.2f}s {min(lats):5.2f}s {max(lats):5.2f}s"
            f" {statistics.mean(r['num_results'] for r in ok):12.1f}"
            f" {statistics.mean(len(r['domains']) for r in ok):12.1f}"
            f" {len(rows) - len(ok):7}"
        )


if __name__ == "__main__":
    main()
