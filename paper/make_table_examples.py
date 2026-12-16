"""Generate LaTeX table of example statistics from the .cyg files.

Reads the .cyg files Step 1 planned (bin/cyg/manifest.txt), keeps the
wordnets that have at least one example, and prints a LaTeX tabular with
included/excluded counts.  An example of a sense is included (the merge
takes it); an example that names only a concept (a synset example no sense
could be found for) is excluded, as the merge does not take it.

Usage:
    uv run python paper/make_table_examples.py
"""

from __future__ import annotations

from pathlib import Path

from latex_utils import WORDNET_NAMES, fmt_int

from cygnet_build.format import cyg
from cygnet_build.presynth import read_manifest

_CYG_DIR = Path(__file__).resolve().parent.parent / "bin" / "cyg"


def example_rows(cyg_dir: Path) -> list[tuple[str, int, int]]:
    """(wordnet name, examples included, examples excluded) per .cyg file
    of the manifest that has any example, sorted by name."""
    rows: list[tuple[str, int, int]] = []
    for name in read_manifest(cyg_dir) or []:
        path = cyg_dir / name
        if not path.exists():
            continue
        included, excluded = cyg.example_counts(path)
        if included + excluded == 0:
            continue
        code = cyg.read_header(path).id
        rows.append((WORDNET_NAMES.get(code, code), included, excluded))
    rows.sort(key=lambda r: r[0].lower())
    return rows


def main() -> None:
    """Count, filter, and print the LaTeX tabular."""
    lines = [
        r"\begin{table}",
        r"    \centering",
        r"    \small",
        r"    \begin{tabular}{lrr} \toprule",
        r"         Wordnet & \# Included & \# Excluded \\ \midrule",
    ]
    for name, included, excluded in example_rows(_CYG_DIR):
        lines.append(f"         {name} & {fmt_int(included)} & {fmt_int(excluded)} \\\\")
    lines += [
        r"    \bottomrule",
        r"    \end{tabular}",
        r"    \caption{Statistics of Examples}",
        r"    \label{tab:examples}",
        r"\end{table}",
    ]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
