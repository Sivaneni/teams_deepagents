"""Inspect conversations stored in Postgres.

  uv run show_threads.py               # list conversations (Teams conversation ids)
  uv run show_threads.py <thread_id>   # print that conversation's messages
"""

import asyncio
import sys

from dotenv import load_dotenv

load_dotenv()

from agent import build_agent, open_checkpointer  # noqa: E402


async def main() -> None:
    async with open_checkpointer() as (saver, store):
        print(f"store: {store}\n")
        if len(sys.argv) < 2:
            async with saver.conn.connection() as conn:
                rows = await (await conn.execute(
                    "SELECT thread_id, count(*) AS checkpoints FROM checkpoints "
                    "WHERE checkpoint_ns = '' GROUP BY thread_id ORDER BY 1"
                )).fetchall()
            for r in rows:
                print(f"{r['checkpoints']:>4} checkpoints  {r['thread_id']}")
            print(f"\n{len(rows)} conversation(s)")
            return

        state = await build_agent(saver).aget_state({"configurable": {"thread_id": sys.argv[1]}})
        for m in state.values.get("messages", []):
            text = m.content if isinstance(m.content, str) else str(m.content)
            calls = getattr(m, "tool_calls", None)
            print(f"[{m.type:>5}] {text}" + (f"  tool_calls={[c['name'] for c in calls]}" if calls else ""))
        if state.interrupts:
            print("\n(waiting for approval)")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
