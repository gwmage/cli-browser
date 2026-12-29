import argparse
import asyncio
import json
import sys
from pathlib import Path

from .agent import agent_config, run_task
from .profiles import RequestSettings
from .workspace import Workspace

TASK_COMMANDS = {"exec", "session", "memory", "routine"}


def _agent_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", help="Responses API model. Defaults to OPENAI_MODEL.")
    parser.add_argument("--allow-write", action="store_true", help="Allow form submissions and write requests.")
    parser.add_argument("--chromium", action="store_true", help="Make headless Chromium available to the agent.")
    parser.add_argument("--chromium-profile-dir", type=Path, help="Use a dedicated persistent Chromium profile.")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--instructions", type=Path, action="append", default=[], help="Load a Markdown workflow instruction file.")


def add_task_commands(commands) -> None:
    execute = commands.add_parser("exec", help="Run a natural-language browser task with a configured model.")
    execute.add_argument("prompt")
    _agent_flags(execute)

    sessions = commands.add_parser("session", help="List, inspect, steer, stop, or resume saved agent tasks.")
    session = sessions.add_subparsers(dest="action", required=True)
    session.add_parser("list").add_argument("--limit", type=int, default=20)
    for action in ("inspect", "resume", "stop"):
        session.add_parser(action).add_argument("id")
    steer = session.add_parser("steer")
    steer.add_argument("id")
    steer.add_argument("message")

    notes = commands.add_parser("memory", help="Manage private workspace notes searchable by agents.")
    memory = notes.add_subparsers(dest="action", required=True)
    remember = memory.add_parser("remember")
    remember.add_argument("name")
    remember.add_argument("content")
    search = memory.add_parser("search")
    search.add_argument("query")
    search.add_argument("--semantic", action="store_true", help="Use the configured embeddings API to rank saved notes.")
    search.add_argument("--embedding-model", help="Override the semantic search embedding model.")
    search.add_argument("--limit", type=int, default=10)
    memory.add_parser("list")
    memory.add_parser("forget").add_argument("name")

    scheduled = commands.add_parser("routine", help="Manage recurring tasks and run a local scheduler.")
    routine = scheduled.add_subparsers(dest="action", required=True)
    add = routine.add_parser("add")
    add.add_argument("name")
    add.add_argument("prompt")
    add.add_argument("--every", type=int, required=True, metavar="MINUTES")
    _agent_flags(add)
    routine.add_parser("list")
    for action in ("pause", "resume"):
        routine.add_parser(action).add_argument("name")
    routine.add_parser("run-due")
    routine.add_parser("watch")


def _config(args: argparse.Namespace) -> dict:
    instructions = "\n\n".join(path.read_text(encoding="utf-8-sig") for path in args.instructions)
    return agent_config(args.model, allow_write=args.allow_write, chromium=args.chromium,
                        profile_dir=args.chromium_profile_dir, max_turns=args.max_turns, instructions=instructions)


async def _run_due(workspace: Workspace, settings: RequestSettings, watch: bool) -> dict:
    while True:
        runs = [await run_task(workspace, task_id, settings) for task_id in workspace.due_tasks()]
        if not watch:
            return {"runs": runs}
        for run in runs:
            print(json.dumps(run, ensure_ascii=True), flush=True)
        await asyncio.sleep(15)


def run_task_command(args: argparse.Namespace, settings: RequestSettings) -> dict:
    workspace = Workspace(args.workspace)
    if args.command == "exec":
        task = workspace.create(args.prompt, _config(args))
        print(f"Task {task['id']}", file=sys.stderr, flush=True)
        return asyncio.run(run_task(workspace, task["id"], settings))

    match args.command, args.action:
        case "session", "list":
            return workspace.list_tasks(args.limit)
        case "session", "inspect":
            return workspace.task(args.id)
        case "session", "resume":
            return asyncio.run(run_task(workspace, args.id, settings))
        case "session", "stop":
            return workspace.stop(args.id)
        case "session", "steer":
            return workspace.steer(args.id, args.message)
        case "memory", "remember":
            return workspace.remember(args.name, args.content)
        case "memory", "search":
            if args.semantic:
                from .semantic import search_semantic

                return asyncio.run(search_semantic(workspace, args.query, args.limit, args.embedding_model))
            return workspace.search_memory(args.query, args.limit)
        case "memory", "list":
            return workspace.search_memory("", limit=50)
        case "memory", "forget":
            return workspace.forget(args.name)
        case "routine", "add":
            return workspace.add_routine(args.name, args.every, args.prompt, _config(args))
        case "routine", "list":
            return workspace.list_routines()
        case "routine", "pause" | "resume":
            return workspace.enable_routine(args.name, enabled=args.action == "resume")
        case "routine", "run-due" | "watch":
            return asyncio.run(_run_due(workspace, settings, watch=args.action == "watch"))
    raise AssertionError(f"Unexpected task command {args.command} {args.action}")
