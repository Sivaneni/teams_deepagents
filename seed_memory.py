"""Load SOPs / runbooks / copybooks from a local folder into a team's shared memory.

  uv run seed_memory.py <team_id> <folder>             # load / update -> /memories/sops/
  uv run seed_memory.py <team_id> <folder> --into copybooks   # -> /memories/copybooks/
  uv run seed_memory.py <team_id> <folder> --dry-run   # show what would be loaded
  uv run seed_memory.py <team_id> <folder> --prune     # also remove files that are
                                                       # no longer in the folder (same --into only)

  <team_id>: "default" for personal chats / Playground, or the Teams team id
             (see `uv run show_threads.py --memory` or the bot log).

Re-running is safe: files are overwritten with the current version (idempotent).
The agent can read these files but cannot change them.
"""

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=True)

from agent import open_persistence, team_namespace, write_team_file  # noqa: E402

EXTENSIONS = {".md", ".txt", ".cpy", ".cbl", ".cob", ".copy"}
TARGETS = ("sops", "copybooks")
MAX_BYTES = 200_000  # keep single files readable for the agent


async def main(team_id: str, folder: str, dry_run: bool, prune: bool, into: str = "sops") -> None:
    root = Path(folder)
    if not root.is_dir():
        sys.exit(f"Folder not found: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in EXTENSIONS)
    if not files:
        sys.exit(f"No {sorted(EXTENSIONS)} files in {root}")

    async with open_persistence() as (saver, store, label):
        if not hasattr(saver, "conn"):
            sys.exit("DATABASE_URL is not set in .env - seeding in-memory would be lost.")
        print(f"store: {label}   team: {team_id}\n")

        wanted: set[str] = set()
        for f in files:
            key = f"/{into}/" + f.relative_to(root).as_posix()
            wanted.add(key)
            size = f.stat().st_size
            if size > MAX_BYTES:
                print(f"  SKIP  /memories{key}  ({size:,} bytes > {MAX_BYTES:,}; split it)")
                continue
            print(f"  {'would load' if dry_run else 'load'}  /memories{key}  ({size:,} bytes)")
            if not dry_run:
                text = f.read_text(encoding="utf-8", errors="replace")
                await write_team_file(store, team_id, key, text)

        if prune:
            existing = await store.asearch(team_namespace(team_id), limit=10_000)
            for item in existing:
                if item.key.startswith(f"/{into}/") and item.key not in wanted:
                    print(f"  {'would remove' if dry_run else 'remove'}  /memories{item.key}")
                    if not dry_run:
                        await store.adelete(team_namespace(team_id), item.key)

        print("\n(dry run - nothing written)" if dry_run else "\ndone")


if __name__ == "__main__":
    argv = sys.argv[1:]
    into = "sops"
    if "--into" in argv:
        k = argv.index("--into")
        into = argv[k + 1] if k + 1 < len(argv) else ""
        del argv[k:k + 2]
        if into not in TARGETS:
            sys.exit(f"--into must be one of {', '.join(TARGETS)}")
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(args[0], args[1], "--dry-run" in argv, "--prune" in argv, into))
