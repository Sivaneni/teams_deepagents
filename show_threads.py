"""Inspect conversations stored in Postgres.

  uv run show_threads.py               # list conversations (Teams conversation ids)
  uv run show_threads.py <thread_id>   # print that conversation's messages
  uv run show_threads.py --memory      # list every team's shared /memories/ files
  uv run show_threads.py --memory <team_id>   # print one team's memory files with content
"""

import asyncio
import sys

from dotenv import load_dotenv

load_dotenv(override=True)

from agent import build_agent, open_persistence, team_namespace  # noqa: E402


async def show_memory(store, team_id: str | None) -> None:
    if team_id is None:
        namespaces = await store.alist_namespaces(prefix=("teams",), limit=1000)
        if not namespaces:
            print("No team memory saved yet.")
        for ns in namespaces:
            items = await store.asearch(ns, limit=1000)
            print(f"{len(items):>4} file(s)  team={ns[1]}")
        return
    for it in sorted(await store.asearch(team_namespace(team_id), limit=1000), key=lambda i: i.key):
        print(f"--- /memories{it.key}  (updated {it.updated_at:%Y-%m-%d %H:%M} UTC)")
        print(it.value.get("content", ""))


async def main() -> None:
    async with open_persistence() as (saver, mem_store, store):
        print(f"store: {store}\n")
        if not hasattr(saver, "conn"):
            sys.exit("DATABASE_URL is not set in .env - nothing is stored. "
                     "Add: DATABASE_URL=postgresql://agent:agent@127.0.0.1:5433/agent")
        if len(sys.argv) > 1 and sys.argv[1] == "--memory":
            await show_memory(mem_store, sys.argv[2] if len(sys.argv) > 2 else None)
            return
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
