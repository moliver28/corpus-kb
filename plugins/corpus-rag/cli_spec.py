"""The ``corpus-rag`` argument parser and command map (issues #351, #353, #354).

``bin/corpus-rag`` stays thin: build the parser, dispatch to one command
body. Every per-study command takes ``-p <slug>``; the 4-step selection
lives in ``study_registry.resolve_study``. The ``codify`` group holds
the chunk-coding commands (issue #354); each sends one coding op through
the op runner. The setup-wave commands (``setup``, ``snooze``,
``decline``, ``pause``, ``resume``, ``signals``, ``plugin-doctor``) run
from the folder they act on.
"""

from __future__ import annotations

import argparse

import codify_commands
import guide_command
import setup_commands
import setup_controls
import study_admin
import study_commands
import study_maintenance
import study_query
import study_queue
import uxr_analysis
import uxr_common

PARADIGMS = ("codebook", "reflexive")

# argparse cannot resume a ``nargs="*"`` positional after an optional,
# so `op <name> -p <slug> key=value` fails as written. The op command's
# own flags move to the front before parsing (issue #354 skill test).
_OP_FLAGS_WITH_VALUE = ("-p", "--study-slug", "--json")
_OP_FLAGS_SELF_VALUED = ("--study-slug=", "--json=")


def _op_normalized(argv: list[str]) -> list[str] | None:
    """The ``op`` tokens reordered (optionals first), or None when not ``op``."""
    if not argv or argv[0] != "op" or any(t in ("-h", "--help") for t in argv):
        return None
    options: list[str] = []
    bare: list[str] = []
    i = 1
    while i < len(argv):
        token = argv[i]
        if token in _OP_FLAGS_WITH_VALUE:
            options.append(token)
            if i + 1 < len(argv):
                i += 1
                options.append(argv[i])
        elif token.startswith(_OP_FLAGS_SELF_VALUED):
            options.append(token)
        else:
            bare.append(token)
        i += 1
    return ["op", *options, *bare]


def parse_argv(
    argv: list[str], parser: argparse.ArgumentParser | None = None
) -> argparse.Namespace:
    """The real entry parse: ``op`` optionals may sit between the pairs."""
    parser = parser or build_parser()
    ordered = _op_normalized(argv)
    return parser.parse_args(ordered if ordered is not None else argv)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="corpus-rag", description="Corpus-KB plugin helper with study registry."
    )
    subs = parser.add_subparsers(dest="command", required=True)

    status = subs.add_parser("status", help="Per-study status; doctor decides the verdict.")
    status.add_argument("-p", "--study-slug", default=None, help="The study slug")

    subs.add_parser("connect", help="Print the MCP config JSON that pins the master database.")

    prov = subs.add_parser(
        "provision", help="Add one project. The first call creates the master database."
    )
    prov.add_argument("slug", nargs="?", default=None, help="The study slug, like interview-study")
    prov.add_argument("-p", "--study-slug", dest="study_slug_flag", help="Same as the positional")
    prov.add_argument(
        "--backend", default=None, help="The storage backend. Only duckdb is supported."
    )
    prov.add_argument(
        "--project-id",
        default=None,
        help="0.7.x compatibility: routes to raw-provision (Track C raw tables)",
    )

    raw = subs.add_parser(
        "raw-provision", help="Create the Track C raw table for one project slug."
    )
    raw.add_argument("slug", nargs="?", default=None, help="The project slug, like meeting-notes")
    raw.add_argument("-p", "--study-slug", dest="study_slug_flag", help="Same as the positional")
    raw.add_argument("--project-id", default=None, help="Research project id")

    subs.add_parser("list", help="Master database, port, up or down, and the projects.")

    use = subs.add_parser("use", help="Set the active study.")
    use.add_argument("slug", nargs="?", default=None, help="A study slug from corpus-rag list")
    use.add_argument("-p", "--study-slug", dest="study_slug_flag", help="Same as the positional")

    serve = subs.add_parser("serve", help="Start the master server.")
    serve.add_argument("-p", "--study-slug", default=None, help="The study slug")

    stop = subs.add_parser("stop", help="Stop the master server. It serves every project.")
    stop.add_argument("-p", "--study-slug", default=None, help="The study slug")

    ingest = subs.add_parser("ingest", help="Ingest one file or folder into the study.")
    ingest.add_argument("path", help="The file or folder to ingest")
    ingest.add_argument("-p", "--study-slug", default=None, help="The study slug")

    search = subs.add_parser("search", help="Hybrid or context search in the study.")
    search.add_argument("query", help="The search text")
    search.add_argument("-p", "--study-slug", default=None, help="The study slug")
    search.add_argument("-k", type=int, default=5, help="How many hits (default 5)")
    search.add_argument(
        "--mode", choices=("hybrid", "context"), default="hybrid", help="Search mode"
    )
    search.add_argument(
        "--context-chunks", type=int, default=2, help="Context chunks per hit (context mode)"
    )

    similar = subs.add_parser("similar", help="Chunks nearest to one stored chunk.")
    similar.add_argument("chunk_id", help="The stored chunk id")
    similar.add_argument("-p", "--study-slug", default=None, help="The study slug")
    similar.add_argument("-k", type=int, default=5, help="How many hits (default 5)")

    ask = subs.add_parser("ask", help="A cited answer from the study.")
    ask.add_argument("question", help="The question text")
    ask.add_argument("-p", "--study-slug", default=None, help="The study slug")

    guide = subs.add_parser(
        "guide", help="Find the right corpus command for a goal in plain words."
    )
    guide.add_argument(
        "goal", help='The goal in plain words, like "find duplicate transcripts"'
    )
    guide.add_argument("-k", type=int, default=5, help="How many matches (default 5)")

    sql = subs.add_parser("sql", help="Read-only SQL against the study database.")
    sql.add_argument("query", help="A SELECT statement")
    sql.add_argument("-p", "--study-slug", default=None, help="The study slug")

    events = subs.add_parser("events", help="Event-store health for the study.")
    events.add_argument("-p", "--study-slug", default=None, help="The study slug")

    doctor = subs.add_parser("doctor", help="Engine diagnostics with the study's database.")
    doctor.add_argument("-p", "--study-slug", default=None, help="The study slug")

    migrate = subs.add_parser("migrate", help="Apply pending migrations to the master database.")
    migrate.add_argument("study_slug", nargs="?", default=None, help="A study slug")
    migrate.add_argument(
        "-p", "--study-slug", dest="study_slug_flag", help="Same as the positional"
    )
    migrate.add_argument("--all", action="store_true", help="Same as no flag; kept for old scripts")
    migrate.add_argument(
        "--reset-embeddings", action="store_true", help="Accept that heavy migrations drop vectors"
    )

    reembed = subs.add_parser("reembed", help="Rebuild missing vectors for the study.")
    reembed.add_argument("-p", "--study-slug", default=None, help="The study slug")
    reembed.add_argument("--limit", type=int, default=None, help="Cap on chunks re-embedded")

    backup = subs.add_parser("backup", help="Back the master database up (DuckDB file copy).")
    backup.add_argument(
        "study_slug", nargs="?", default=None, help="Ignored; the backup covers the master database"
    )
    backup.add_argument("-p", "--study-slug", dest="study_slug_flag", help="Same as the positional")
    backup.add_argument(
        "--keep",
        type=int,
        default=0,
        help="Keep only the newest N timestamped copies (0 keeps all)",
    )

    ops = subs.add_parser("ops", help="The live op inventory.")
    ops.add_argument("--family", default=None, help="Only this family")

    drain = subs.add_parser("drain", help="Send the study folder's pending ingest queue.")
    drain.add_argument("-p", "--study-slug", default=None, help="The study slug")
    drain.add_argument(
        "--approve",
        action="store_true",
        help="Drain even when auto_ingest is off for this study",
    )

    op = subs.add_parser("op", help="Run any op against the study server.")
    op.add_argument("name", help="The op name from corpus-rag ops")
    op.add_argument("pairs", nargs="*", default=[], help="key=value arguments")
    op.add_argument("--json", default=None, help="A JSON object merged under the pairs")
    op.add_argument("-p", "--study-slug", default=None, help="The study slug")

    subs.add_parser(
        "bootstrap",
        help="Install uv, Python 3.12, Ollama and the embedding model when missing.",
    )

    engine = subs.add_parser("engine", help="Manage the engine install in the state folder.")
    engine_subs = engine.add_subparsers(dest="engine_command", required=True)
    inst = engine_subs.add_parser(
        "install",
        help="Clone the engine at tag corpus-rag-v<version> and sync it with uv.",
    )
    inst.add_argument(
        "--force", action="store_true", help="Reinstall, even when this version is already present."
    )
    extra = engine_subs.add_parser(
        "extra", help="Install a heavy optional extra (late chunking, topics) on request."
    )
    extra.add_argument("name", choices=("latechunk", "topics"))
    engine_subs.add_parser(
        "ensure",
        help="Install the engine only when none is present. Setup runs this first.",
    )

    codify = subs.add_parser(
        "codify",
        help="Chunk coding: provision with a paradigm, pool, code, reliability, export.",
    )
    codify_subs = codify.add_subparsers(dest="codify_command", required=True)

    cprov = codify_subs.add_parser(
        "provision", help="Provision a study (when new) and record its paradigm."
    )
    cprov.add_argument("slug", help="The study slug, like interview-study")
    cprov.add_argument(
        "--paradigm", required=True, choices=PARADIGMS, help="codebook (deductive) or reflexive"
    )
    cprov.add_argument(
        "--backend", default=None, help="The storage backend. Only duckdb is supported."
    )

    cload = codify_subs.add_parser(
        "load-codebook", help="Validate, embed, and load one codebook; prints its version id."
    )
    cload.add_argument("file", help="The codebook JSON file")
    cload.add_argument("-p", "--study-slug", default=None, help="The study slug")

    cpool = codify_subs.add_parser(
        "pool", help="Pool keyword and vector candidates for the codebook."
    )
    cpool.add_argument(
        "--codebook-version", default=None, help="A version id (default: the latest)"
    )
    cpool.add_argument("-p", "--study-slug", default=None, help="The study slug")

    ccode = codify_subs.add_parser("code", help="Code one batch of cells.")
    ccode.add_argument("--cells", required=True, help="The cells JSON file")
    ccode.add_argument("--coder", default=None, help="The coder tag, like gpt-x")
    ccode.add_argument("--model", default=None, help="The model tag")
    ccode.add_argument("--batch-id", default=None, help="A batch label for the ledger")
    ccode.add_argument("--coding-pass", type=int, default=None, help="The coding pass number")
    ccode.add_argument(
        "--bands", default=None, help='Routing bands JSON, e.g. {"high":0.9,"mid":0.7,"low":0.5}'
    )
    ccode.add_argument("-p", "--study-slug", default=None, help="The study slug")

    crel = codify_subs.add_parser(
        "reliability", help="Alpha and kappa reliability (codebook studies only)."
    )
    crel.add_argument("--per-code-min", type=int, default=5, help="Sampled rows per code")
    crel.add_argument("--seed", type=int, default=17, help="Sampling seed")
    crel.add_argument("-p", "--study-slug", default=None, help="The study slug")

    ccal = codify_subs.add_parser(
        "calibrate-floors", help="Calibrate one code's floors from a labels file."
    )
    ccal.add_argument("labels", help="The labels JSON file (code id plus chunk ids)")
    ccal.add_argument("-p", "--study-slug", default=None, help="The study slug")

    csat = codify_subs.add_parser(
        "saturation", help="The saturation signal and the batch stop rule."
    )
    csat.add_argument("--batch-id", default=None, help="The batch for the stop rule")
    csat.add_argument("--threshold", type=float, default=0.05, help="Stop-rule threshold")
    csat.add_argument("--min-samples", type=int, default=50, help="Stop-rule sample floor")
    csat.add_argument("-p", "--study-slug", default=None, help="The study slug")

    cstat = codify_subs.add_parser(
        "status", help="Coding corpus counts, coverage by disposition, routes."
    )
    cstat.add_argument("-p", "--study-slug", default=None, help="The study slug")

    cexp = codify_subs.add_parser(
        "export", help="Accepted codes joined with chunk text and document source."
    )
    cexp.add_argument("--format", choices=("json", "csv"), default="json", help="Output format")
    cexp.add_argument("-p", "--study-slug", default=None, help="The study slug")

    ccells = codify_subs.add_parser(
        "cells", help="Build the next cells file for one coder (up to five candidates per cell)."
    )
    ccells.add_argument("--coder", required=True, help="The coder tag the cells are for")
    ccells.add_argument("--limit", type=int, default=None, help="Cap on chunks (default 100)")
    ccells.add_argument("--out", default="cells.json", help="Where to write the file")
    ccells.add_argument("-p", "--study-slug", default=None, help="The study slug")

    setup = subs.add_parser(
        "setup", help="Guided folder setup: questions, journaled apply, and undo."
    )
    setup.add_argument(
        "--questions",
        action="store_true",
        help="Preflight and question payload. Changes nothing.",
    )
    setup.add_argument(
        "--backend",
        choices=("duckdb",),
        default=None,
        help="Pre-answer the backend question (with --questions) and scope its checks",
    )
    setup.add_argument("--apply", action="store_true", help="Run or resume the journaled steps.")
    setup.add_argument(
        "--answers",
        default=None,
        help="Answers JSON keyed by question header, or @file",
    )
    setup.add_argument("--off", action="store_true", help="Undo this folder's setup steps.")
    setup.add_argument("--all", action="store_true", help="With --off: every folder setup enabled.")

    snooze = subs.add_parser("snooze", help="Hide the setup offer here for N days.")
    snooze.add_argument("--days", type=int, default=7, help="Days to hide the offer (default 7)")

    subs.add_parser("decline", help="Never offer setup in this folder.")
    subs.add_parser("pause", help="Silence this folder's hooks. The master server keeps running.")
    subs.add_parser("resume", help="Run this folder's hooks again.")
    subs.add_parser("signals", help="Print the folder's signal-scan counts.")

    uxr_common.add_uxr_subparser(subs)

    plugindoctor = subs.add_parser(
        "plugin-doctor", help="Plugin health: versions, hooks, triggers, folder state."
    )
    plugindoctor.add_argument(
        "--bundle", action="store_true", help="Write a redacted JSON file for a bug report."
    )
    return parser


HANDLERS = {
    "status": study_commands.cmd_status,
    "connect": study_commands.cmd_connect,
    "provision": study_admin.cmd_provision,
    "raw-provision": study_admin.cmd_raw_provision,
    "list": study_commands.cmd_list,
    "use": study_commands.cmd_use,
    "serve": study_commands.cmd_serve,
    "stop": study_commands.cmd_stop,
    "ingest": study_query.cmd_ingest,
    "search": study_query.cmd_search,
    "similar": study_query.cmd_similar,
    "ask": study_query.cmd_ask,
    "guide": guide_command.cmd_guide,
    "sql": study_query.cmd_sql,
    "events": study_query.cmd_events,
    "doctor": study_admin.cmd_doctor,
    "migrate": study_admin.cmd_migrate,
    "reembed": study_admin.cmd_reembed,
    "backup": study_maintenance.cmd_backup,
    "ops": study_maintenance.cmd_ops,
    "op": study_maintenance.cmd_op,
    "drain": study_queue.cmd_drain,
    "codify": codify_commands.cmd_codify,
    "setup": setup_commands.cmd_setup,
    "snooze": setup_controls.cmd_snooze,
    "decline": setup_controls.cmd_decline,
    "pause": setup_controls.cmd_pause,
    "resume": setup_controls.cmd_resume,
    "signals": setup_controls.cmd_signals,
    "plugin-doctor": setup_controls.cmd_plugin_doctor,
    "uxr": uxr_analysis.cmd_uxr,
}
