import asyncio
import time
import uuid

from grounding_agent import handle

THREAD_ID = uuid.uuid4().hex

CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
DIM = "\033[2m"
RESET = "\033[0m"

LABELS = {
    "immediate": f"{CYAN}[instant]{RESET} ",
    "grounded": f"{GREEN}[grounded]{RESET}",
    "status": f"{YELLOW}[status]{RESET}  ",
}


SPINNER_FRAMES = "|/-\\"
CLEAR_LINE = "\r\033[K"


def print_event(event, start):
    elapsed = time.monotonic() - start
    label = LABELS.get(event["kind"], f"[{event['kind']}]")
    print(f"  {DIM}{elapsed:5.2f}s{RESET} {label} {event['text']}")


async def next_event_with_spinner(events, start):
    task = asyncio.ensure_future(anext(events))
    frame = 0
    while not task.done():
        done, _ = await asyncio.wait({task}, timeout=0.1)
        if done:
            break
        elapsed = time.monotonic() - start
        spin = SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]
        print(f"{CLEAR_LINE}  {DIM}{spin} searching... {elapsed:4.1f}s{RESET}", end="", flush=True)
        frame += 1
    print(CLEAR_LINE, end="")
    return await task


async def run_query(query):
    start = time.monotonic()
    events = handle(query, THREAD_ID)
    waiting_for_grounded = False
    while True:
        try:
            if waiting_for_grounded:
                event = await next_event_with_spinner(events, start)
            else:
                event = await anext(events)
        except StopAsyncIteration:
            break
        print_event(event, start)
        waiting_for_grounded = event["kind"] in ("immediate", "status")


def main():
    print("Grounding layer chat. Ctrl+C to exit.")
    while True:
        try:
            query = input("\n> ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            break
        if not query:
            continue
        asyncio.run(run_query(query))


if __name__ == "__main__":
    main()
