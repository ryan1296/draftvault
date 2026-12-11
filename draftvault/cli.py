"""draftvault command line: run the agent, browse versions, restore."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from . import retention
from .agent import Agent, open_vault, setup_logging
from .config import load_config


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _fmt_time(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="draftvault", description="Local version history for office files.")
    p.add_argument("--config", help="Path to config JSON")
    p.add_argument("--vault", help="Override vault directory")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run the background agent")
    r.add_argument("--verbose", action="store_true")
    sub.add_parser("scan", help="Run one capture pass (all sources) and exit")

    ls = sub.add_parser("list", help="List files with history")
    ls.add_argument("filter", nargs="?", help="Substring of path or document name")

    vs = sub.add_parser("versions", help="Show versions of a file (exact path or substring)")
    vs.add_argument("target")

    rs = sub.add_parser("restore", help="Write a version back to disk")
    rs.add_argument("version_id", type=int)
    rs.add_argument("--to", help="Destination path (default: next to the original, renamed)")
    rs.add_argument("--overwrite", action="store_true")

    sub.add_parser("prune", help="Apply retention now")
    sub.add_parser("stats", help="Vault statistics")
    sub.add_parser("config", help="Print effective config")
    return p


def main(argv: list[str] | None = None, policy_reader=None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config, policy_reader=policy_reader)
    if args.vault:
        cfg.vault_dir = args.vault

    if args.cmd == "config":
        print(cfg.to_json())
        return 0

    vault = open_vault(cfg)
    try:
        if args.cmd == "run":
            setup_logging(cfg, args.verbose)
            Agent(cfg, vault).run_forever()
        elif args.cmd == "scan":
            cfg.settle_seconds = 0
            res = Agent(cfg, vault).run_all_now()
            counts = {k: len(v) for k, v in res.items() if isinstance(v, list)}
            print(json.dumps(counts))
        elif args.cmd == "list":
            rows = vault.list_files(args.filter)
            for f in rows:
                print(f"{f.versions:>4}  {_fmt_time(f.latest_at)}  {_fmt_size(f.total_size):>9}  {f.path}")
            if not rows:
                print("No matching files.")
        elif args.cmd == "versions":
            vers = vault.versions_for(args.target) or vault.search_versions(args.target)
            for v in vers:
                label = f"  [{v.app}: {v.note}]" if v.source != "watch" else ""
                print(f"#{v.id:<6} {v.captured_local}  {v.source:<12} {_fmt_size(v.size):>9}  {v.path}{label}")
            if not vers:
                print("No versions found.")
        elif args.cmd == "restore":
            dest = vault.restore(args.version_id, dest=args.to, overwrite=args.overwrite)
            print(f"Restored to {dest}")
        elif args.cmd == "prune":
            rep = retention.enforce(vault, max_age_days=cfg.max_age_days,
                                    max_total_bytes=cfg.max_total_bytes, keep_latest=cfg.keep_latest)
            print(json.dumps(rep.__dict__))
        elif args.cmd == "stats":
            print(json.dumps(vault.stats(), indent=2))
        return 0
    except (KeyError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        vault.close()


if __name__ == "__main__":
    raise SystemExit(main())
