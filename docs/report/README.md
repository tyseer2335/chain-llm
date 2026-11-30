# Final report

The CSC490 final report, in LaTeX. The spec allows 12 pages including figures and appendices; references don't count.

| File | What it is |
|---|---|
| `main.tex` | Preamble, title, and the order of sections |
| `sections/*.tex` | One file per section, so two people can edit different sections without conflicts |
| `references.bib` | BibTeX for every source |
| `citations.md` | What each reference is for and how it was checked |

## Build

```bash
brew install tectonic
```

```bash
cd docs/report && tectonic main.tex
```

Tectonic fetches the LaTeX packages it needs on the first run, and runs BibTeX itself. The PDF is `main.pdf`, which git ignores.

**The submitted PDF is [`final_report.pdf`](final_report.pdf)**, a copy of `main.pdf` committed so it can be read without building. After changing the report, rebuild and copy it over: `cp main.pdf final_report.pdf`.

## Placeholders

Anything we don't have yet is marked `\todo{...}` and shows in red in the PDF. Before submitting, change `\drafttrue` to `\draftfalse` in `main.tex`: the build then fails on any `\todo` left.

Most placeholders are waiting on one of these:
- **Production numbers** from Track B (benchmarks, chunk-size sweep, correctness test).
- **Track A task 5** (low-memory rings).
- **The team reflection** and author names.
