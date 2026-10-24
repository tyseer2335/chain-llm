#!/usr/bin/env python3
"""Draw the A2 Part 3 pipeline diagrams (Figures 1 and 2 of the report) as SVG and render
them to PNG with headless Chrome.

    python3 docs/diagrams/part3/make_diagrams.py

Each diagram is 800 units wide with 13-15 px text, so it stays readable when placed at
page width in the report (about 9 pt). PNGs are rendered at 3x.
"""

import html
import subprocess
from pathlib import Path

OUT = Path(__file__).parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W = 800

FONT = "'Helvetica Neue', Helvetica, Arial, sans-serif"
MONO = "Menlo, 'SF Mono', Consolas, monospace"
INK, QUIET, LINE, LANE = "#111827", "#4b5563", "#9ca3af", "#f3f4f6"
ACCENT, ACCENT_BG = "#2563eb", "#eff6ff"
BAD, BAD_BG = "#b91c1c", "#fef2f2"
WARN, WARN_BG = "#b45309", "#fffbeb"
GOOD, GOOD_BG = "#15803d", "#f0fdf4"
NEXT = "#9ca3af"


class Svg:
    def __init__(self, height):
        self.h = height
        self.parts = []

    def add(self, s):
        self.parts.append(s)

    def text(self, x, y, s, size=13, weight=400, fill=INK, anchor="start", family=FONT, italic=False):
        style = " font-style='italic'" if italic else ""
        self.add(f"<text x='{x}' y='{y}' font-size='{size}' font-weight='{weight}' fill='{fill}' "
                 f"text-anchor='{anchor}' font-family=\"{family}\" xml:space='preserve'{style}>{html.escape(s)}</text>")

    def rect(self, x, y, w, h, fill="white", stroke=LINE, sw=1.25, rx=8, dash=None):
        d = f" stroke-dasharray='{dash}'" if dash else ""
        self.add(f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='{rx}' fill='{fill}' "
                 f"stroke='{stroke}' stroke-width='{sw}'{d}/>")

    def badge(self, x, y, label, color=QUIET, anchor="start"):
        w = len(label) * 6.3 + 14
        if anchor == "end":
            x -= w
        self.rect(x, y, w, 19, fill="white", stroke=color, sw=1, rx=9.5)
        self.text(x + w / 2, y + 13.5, label, size=11.5, weight=500, fill=color, anchor="middle")
        return w

    def box(self, x, y, w, h, name, lines=(), badge=None, kind="plain", mono=False, center=False,
            name_size=14.5, line_size=13):
        fill, stroke, sw, name_fill = {
            "plain": ("white", LINE, 1.25, INK),
            "accent": (ACCENT_BG, ACCENT, 2, INK),
            "bad": (BAD_BG, BAD, 1.5, BAD),
            "warn": (WARN_BG, WARN, 1.5, WARN),
            "good": (GOOD_BG, GOOD, 1.5, GOOD),
            "next": ("white", NEXT, 1.25, QUIET),
        }[kind]
        self.rect(x, y, w, h, fill=fill, stroke=stroke, sw=sw, dash="5 4" if kind == "next" else None)
        tx, anchor = (x + w / 2, "middle") if center else (x + 12, "start")
        self.text(tx, y + 23, name, size=name_size, weight=700, fill=name_fill, anchor=anchor)
        for i, line in enumerate(lines):
            self.text(tx, y + 43 + 17 * i, line, size=line_size if not mono else 12,
                      fill=QUIET if kind != "next" else NEXT, anchor=anchor, family=MONO if mono else FONT)
        if badge:
            if center:
                bw = len(badge) * 6.3 + 14
                self.badge(x + w / 2 - bw / 2, y + h - 27, badge, color=stroke if kind != "plain" else QUIET)
            else:
                self.badge(x + w - 10, y + 9, badge, color=stroke if kind != "plain" else QUIET, anchor="end")

    def arrow(self, d, dashed=False, color=LINE):
        dash = " stroke-dasharray='5 4'" if dashed else ""
        marker = "arrow-grey"
        self.add(f"<path d='{d}' fill='none' stroke='{color}' stroke-width='1.5'{dash} marker-end='url(#{marker})'/>")

    def diamond(self, cx, cy, w, h, lines, kind="plain"):
        stroke = {"plain": LINE}[kind]
        pts = f"{cx - w / 2},{cy} {cx},{cy - h / 2} {cx + w / 2},{cy} {cx},{cy + h / 2}"
        self.add(f"<polygon points='{pts}' fill='white' stroke='{stroke}' stroke-width='1.25'/>")
        top = cy - (len(lines) - 1) * 8 + 5
        for i, line in enumerate(lines):
            self.text(cx, top + 16 * i, line, size=13.5, weight=600, anchor="middle")

    def title(self, title, subtitle):
        self.text(16, 30, title, size=17, weight=700)
        self.text(16, 52, subtitle, size=12.5, fill=QUIET)

    def render(self, name):
        svg = (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {W} {self.h}' width='{W}' "
               f"height='{self.h}'><defs><marker id='arrow-grey' viewBox='0 0 10 10' refX='9' refY='5' "
               f"markerWidth='7' markerHeight='7' orient='auto-start-reverse'><path d='M0 0L10 5L0 10z' "
               f"fill='{LINE}'/></marker></defs><rect width='{W}' height='{self.h}' fill='white'/>"
               + "".join(self.parts) + "</svg>")
        (OUT / f"{name}.svg").write_text(svg)
        page = OUT / f".{name}.html"
        page.write_text(f"<html><body style='margin:0;background:white'>{svg}</body></html>")
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        "--force-device-scale-factor=3", f"--window-size={W},{self.h}",
                        f"--screenshot={OUT / (name + '.png')}", page.as_uri()],
                       check=True, capture_output=True)
        page.unlink()
        print(f"wrote {name}.svg and {name}.png")


def lane(s, y, h, name, sub=(), x=8, w=W - 16):
    s.rect(x, y, w, h, fill=LANE, stroke="none", rx=10)
    s.text(22, y + 27, name, size=14.5, weight=700)
    for i, line in enumerate(sub):
        s.text(22, y + 45 + 16 * i, line, size=12, fill=QUIET)


# ---------------------------------------------------------------- 1. architecture / DAG

def architecture():
    s = Svg(842)
    s.title("Pipeline architecture: from the prima.cpp ring through S3 into Postgres",
            "One environment (dev or prod), built by Terraform  ·  solid arrows: data  ·  dashed: nightly backup in prod")
    cx = [150, 366, 582]  # box columns, 200 wide, 16 apart
    bw, bh = 200, 96
    lanes = [70, 198, 326, 454, 582, 710]

    lane(s, lanes[0], 112, "Team and CI", ["who starts things"])
    s.box(cx[0], lanes[0] + 8, bw, bh, "./penv bench, run", ["starts each run on", "the ring over SSM"], badge=None)
    s.badge(cx[0] + 12, lanes[0] + 8 + 67, "bash · AWS SSM")
    s.box(cx[1], lanes[0] + 8, bw, bh, "GitHub Actions", ["builds the node image,", "pipeline code included"])
    s.badge(cx[1] + 12, lanes[0] + 8 + 67, "CI → GHCR")
    s.box(cx[2], lanes[0] + 8, bw, bh, "./penv prompts", ["synthetic, ShareGPT,", "LongBench prompt sets"])
    s.badge(cx[2] + 12, lanes[0] + 8 + 67, "Python")

    lane(s, lanes[1], 112, "Ring", ["4 EC2 nodes"])
    s.box(cx[0], lanes[1] + 8, 416, bh, "prima.cpp ring",
          ["desktop, laptop1, laptop2, phone (simulated limits)",
           "run-prompt.sh uploads each run's log + metadata"])
    s.badge(cx[0] + 12, lanes[1] + 8 + 67, "EC2 · Docker image from GHCR")

    lane(s, lanes[2], 112, "Raw zone", ["data lake"])
    s.box(cx[0], lanes[2] + 8, 632, bh, "S3 results bucket: written once, never modified",
          ["runs/<run_id>/rank0.log, meta.json",
           "prompts/<set>/<version>/  ·  pipeline/<time>.json (audit)"], mono=True)
    s.badge(cx[0] + 12, lanes[2] + 8 + 67, "Amazon S3")

    lane(s, lanes[3], 112, "Pipeline", ["on node 0", "after each run", "nightly 06:30 UTC", "at boot, by hand"])
    s.box(cx[0], lanes[3] + 8, bw, bh, "1 · Extract", ["aws s3 sync: new runs", "and prompt manifests"])
    s.badge(cx[0] + 12, lanes[3] + 8 + 67, "AWS CLI")
    s.box(cx[1], lanes[3] + 8, bw, bh, "2 · Transform", ["parse, validate, dedupe,", "flag, derive metrics"])
    s.badge(cx[1] + 12, lanes[3] + 8 + 67, "Python 3.12 stdlib")
    s.box(cx[2], lanes[3] + 8, bw, bh, "3 · Load", ["CSV → staging tables,", "upsert, one transaction"])
    s.badge(cx[2] + 12, lanes[3] + 8 + 67, "psql")

    lane(s, lanes[4], 112, "Warehouse", ["database prima", "RDS in prod,", "container in dev"])
    s.box(cx[0], lanes[4] + 8, bw, bh, "Report", ["./penv db queries,", "plots, cost model"])
    s.box(cx[1], lanes[4] + 8, bw, bh, "Curated views", ["TTFT by length, speedup,", "correctness, outliers"])
    s.badge(cx[1] + 12, lanes[4] + 8 + 67, "SQL views")
    s.box(cx[2], lanes[4] + 8, bw, bh, "Clean tables", ["runs, run_devices,", "models, prompts, ..."], kind="accent")
    s.badge(cx[2] + 12, lanes[4] + 8 + 67, "PostgreSQL 16", color=ACCENT)

    lane(s, lanes[5], 112, "Backup", ["outside the", "environment"])
    s.box(cx[0], lanes[5] + 8, 632, bh, "Backup bucket (survives deleting prod)",
          ["Nightly 07:00 UTC in prod: pg_dump of the database + copy of the raw zone.",
           "Restored at node 0's boot; the pipeline then re-runs, so tables match S3."])
    s.badge(cx[0] + 12, lanes[5] + 8 + 67, "Amazon S3")

    top = lambda r: lanes[r] + 8
    bot = lambda r: lanes[r] + 8 + bh
    s.arrow(f"M250 {bot(0)} V{top(1)}")                    # bench -> ring
    s.arrow(f"M466 {bot(0)} V{top(1)}")                    # CI image -> ring
    s.arrow(f"M682 {bot(0)} V{top(2)}")                    # prompt sets -> S3
    s.arrow(f"M358 {bot(1)} V{top(2)}")                    # run logs -> S3
    s.arrow(f"M250 {bot(2)} V{top(3)}")                    # S3 -> extract
    s.arrow(f"M350 {top(3) + 48} H{cx[1]}")                # extract -> transform
    s.arrow(f"M566 {top(3) + 48} H{cx[2]}")                # transform -> load
    s.arrow(f"M682 {bot(3)} V{top(4)}")                    # load -> tables
    s.arrow(f"M{cx[2]} {top(4) + 48} H566")                # tables -> views
    s.arrow(f"M{cx[1]} {top(4) + 48} H350")                # views -> report
    s.arrow(f"M682 {bot(4)} V{top(5)}", dashed=True)       # pg_dump -> backup
    s.arrow(f"M782 {top(2) + 48} H793 V{top(5) + 48} H782", dashed=True)  # raw copy -> backup
    s.render("1-architecture")


# ---------------------------------------------------------------- 2. ingest, clean, transform

def ingest_clean_transform():
    s = Svg(826)
    s.text(16, 30, "Ingestion, cleaning and transformation of one run", size=17, weight=700)
    x, w, cx = 24, 430, 239

    s.box(x, 50, w, 60, "1 · Extract", ["We copy new run logs and prompt sets from S3 to node 0."])
    s.badge(x + w - 10, 59, "AWS CLI", anchor="end")
    s.arrow(f"M{cx} 110 V134")

    s.box(x, 134, w, 76, "2 · Parse", ["We read the timings, model details and Halda's device table",
                                       "from each run log."])
    s.badge(x + w - 10, 143, "Python 3.12", anchor="end")
    s.arrow(f"M{cx} 210 V234")

    s.diamond(cx, 278, 250, 88, ["Is the run", "complete?"])
    s.arrow(f"M{cx} 322 V346")
    s.text(cx + 8, 339, "yes", size=12.5, fill=QUIET)

    s.diamond(cx, 390, 250, 88, ["Have we seen", "this log before?"])
    s.arrow(f"M{cx} 434 V458")
    s.text(cx + 8, 451, "no", size=12.5, fill=QUIET)

    s.box(x, 458, w, 60, "3 · Flag", ["We mark runs that need care, like a dropped device."], kind="warn")
    s.arrow(f"M{cx} 518 V542")

    s.box(x, 542, w, 60, "4 · Transform", ["We calculate TTFT, time per token and active devices."])
    s.badge(x + w - 10, 551, "Python 3.12", anchor="end")
    s.arrow(f"M{cx} 602 V626")

    s.box(x, 626, w, 76, "5 · Load", ["We load each table into Postgres in one transaction,",
                                      "so re-running the pipeline changes nothing."], kind="accent")
    s.badge(x + w - 10, 635, "psql · PostgreSQL 16", color=ACCENT, anchor="end")
    s.arrow(f"M{cx} 702 V726")

    s.box(x, 726, w, 76, "6 · Results", ["SQL views compare runs with the same setup",
                                         "and leave out outliers."])
    s.badge(x + w - 10, 735, "SQL views", anchor="end")

    # rejected runs
    rx, rw = 480, 304
    s.box(rx, 240, rw, 76, "Rejected runs", ["Incomplete or duplicate runs go to",
                                              "rejected_runs with the reason."], kind="bad")
    s.arrow(f"M{cx + 125} 278 H{rx}")
    s.text(cx + 133, 270, "no", size=12.5, fill=QUIET)
    s.arrow(f"M{cx + 125} 390 H632 V316")
    s.text(cx + 133, 382, "yes", size=12.5, fill=QUIET)
    s.render("2-ingest-clean-transform")


if __name__ == "__main__":
    architecture()
    ingest_clean_transform()
