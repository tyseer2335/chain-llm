"""Command line for the prima data pipeline (Python 3.12 standard library only, so it
runs on a node's stock python3 with nothing to install).

    python3 -m prima_pipeline ingest --raw DIR --out DIR [--env NAME]
        raw zone (local copy) -> CSVs for sql/load.sql; prints a summary
    python3 -m prima_pipeline prompts synthetic --out DIR [--version v1] [--lengths 128,512]
        write a synthetic prompt set to upload to s3://<results-bucket>/prompts/
"""

import argparse
import json
import sys

from . import ingest, prompts


def main(argv=None):
    parser = argparse.ArgumentParser(prog="prima_pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="raw run logs and prompt manifests -> CSVs")
    p.add_argument("--raw", required=True, help="local copy of the raw zone (runs/, prompts/)")
    p.add_argument("--out", required=True, help="where to write the CSVs")
    p.add_argument("--env", default="unknown", help="environment name for runs whose meta lacks one")

    p = sub.add_parser("prompts", help="build a prompt set")
    p.add_argument("dataset", choices=["synthetic"])
    p.add_argument("--out", required=True)
    p.add_argument("--version", default="v1")
    p.add_argument("--lengths", help="comma-separated token lengths (default: 128 to 16384)")

    args = parser.parse_args(argv)
    if args.command == "ingest":
        summary = ingest.ingest(args.raw, args.out, args.env)
        print(json.dumps(summary, indent=2))
    elif args.command == "prompts":
        lengths = [int(n) for n in args.lengths.split(",")] if args.lengths else prompts.SYNTHETIC_LENGTHS
        records = prompts.synthetic(args.out, args.version, lengths)
        print(f"wrote {len(records)} prompts to {args.out}/synthetic/{args.version}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
