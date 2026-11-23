"""Command line for the prima data pipeline (Python 3.12 standard library only, so it
runs on a node's stock python3 with nothing to install).

    python3 -m prima_pipeline ingest --raw DIR --out DIR [--env NAME]
        raw zone (local copy) -> CSVs for sql/load.sql; prints a summary
    python3 -m prima_pipeline prompts synthetic --out DIR [--version v1] [--lengths 128,512]
    python3 -m prima_pipeline prompts sharegpt  --out DIR [--version v1] [--lengths ...] [--count 3]
    python3 -m prima_pipeline prompts longbench --out DIR [--version v1] [--tasks a,b] [--count 3]
        write a prompt set to upload to s3://<results-bucket>/prompts/ (--count: prompts per
        length bucket for sharegpt, per task for longbench)
    python3 -m prima_pipeline stages RANK0_LOG [--json]
        where prompt time goes per device and link, and the best possible pipeline
        speedup (needs a run made with PRIMA_STAGE_TIMING=1)
"""

import argparse
import json
import sys

from . import ingest, prompts, stages


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prima_pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="raw run logs and prompt manifests -> CSVs")
    p.add_argument("--raw", required=True, help="local copy of the raw zone (runs/, prompts/)")
    p.add_argument("--out", required=True, help="where to write the CSVs")
    p.add_argument("--env", default="unknown", help="environment name for runs whose meta lacks one")

    p = sub.add_parser("prompts", help="build a prompt set")
    p.add_argument("dataset", choices=["synthetic", "sharegpt", "longbench"])
    p.add_argument("--out", required=True)
    p.add_argument("--version", default="v1")
    p.add_argument("--lengths", help="comma-separated token lengths / buckets (synthetic, sharegpt)")
    p.add_argument("--count", type=int, help="prompts per bucket (sharegpt, default 3) or per task (longbench, default 3)")
    p.add_argument("--tasks", help=f"comma-separated LongBench tasks (default: {','.join(prompts.LONGBENCH_DEFAULT)})")
    p.add_argument("--source", help="local file or URL instead of the default download")

    p = sub.add_parser("stages", help="per-device prompt time and the pipeline speedup ceiling")
    p.add_argument("log", help="a rank0.log from a run with PRIMA_STAGE_TIMING=1")
    p.add_argument("--json", action="store_true", help="print the summary as JSON")

    args = parser.parse_args(argv)
    if args.command == "ingest":
        summary = ingest.ingest(args.raw, args.out, args.env)
        print(json.dumps(summary, indent=2))
    elif args.command == "stages":
        with open(args.log, errors="replace") as f:
            summary = stages.summarize(f.read())
        if summary is None:
            print("no stage timings in this log (run with PRIMA_STAGE_TIMING=1)", file=sys.stderr)
            return 1
        print(json.dumps(summary, indent=2) if args.json else stages.render(summary))
    else:  # prompts (argparse allows nothing else)
        lengths = [int(n) for n in args.lengths.split(",")] if args.lengths else None
        report = {}
        if args.dataset == "synthetic":
            records = prompts.synthetic(args.out, args.version, lengths or prompts.SYNTHETIC_LENGTHS)
        elif args.dataset == "sharegpt":
            records, report = prompts.sharegpt(
                args.out, args.version, args.count or 3, lengths or prompts.SHAREGPT_BUCKETS,
                **({"source": args.source} if args.source else {}))
        else:
            tasks = args.tasks.split(",") if args.tasks else prompts.LONGBENCH_DEFAULT
            records, report = prompts.longbench(
                args.out, args.version, tasks, args.count or 3,
                **({"source": args.source} if args.source else {}))
        print(f"wrote {len(records)} prompts to {args.out}/{args.dataset}/{args.version}/")
        if report:
            print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
