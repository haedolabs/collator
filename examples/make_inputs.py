"""Makes the example's records from the text below: every name, date, case, and number in them is made up, in the
shape of a re-analysis of a reincarnation case archive.

    python3 examples/make_inputs.py

The files it writes are kept in the repository, so the demo runs without it; it is here to show how they
were made, and to make them again. The PDFs come from the tests' own maker; the scan needs macOS (sips).
The archive's coded data are drawn from a fixed seed, and the corrected manuscript's figures are computed
from them by the same analysis the demo runs, so the two always agree.
"""
import csv
import importlib.util
import io
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))

from _helpers import make_pdf  # noqa: E402

RESEARCH = HERE / "reincarnation-research" / "inputs"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def table(path: Path, header, rows) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    write(path, buf.getvalue())


def pdf(path: Path, pages, font_size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    make_pdf(path, pages, font_size=font_size)


PAPER = [
    ["DEATH AND MEMORY IN FORTY CASES", "A made-up study for this demo, by A. Example and B. Sample",
     "Journal of Made-Up Studies 12 (2099)", "101"],
    ["Of the 40 cases, 26 (65%) followed a violent death.",
     "The median interval between the death and the birth was 15 months.",
     "Children whose previous personality died violently first spoke of it sooner, r = -.41.", "102"],
    ["We conclude that violent deaths are remembered sooner.", "103"],
]
NOTES = ["Interview notes, case C-07 (made up for this demo)", "2 March 1987, at the family's home.",
         "The child said she lived by the mill", "and had a brother called Ash."]
PUBLISHED = {"violent_share": 0.65, "r_violent_age": -0.41}


def analysis():
    spec = importlib.util.spec_from_file_location("analysis", RESEARCH / "analysis.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.analyse


def cases(seed: int):
    """Forty made-up cases: 25 violent deaths (not the paper's 26), a median interval of 15 months."""
    rnd = random.Random(seed)
    violent = [1] * 25 + [0] * 15
    rnd.shuffle(violent)
    intervals = [rnd.randint(4, 14) for _ in range(19)] + [15, 15] + [rnd.randint(16, 40) for _ in range(19)]
    rnd.shuffle(intervals)
    rows = []
    for i in range(40):
        statements = rnd.randint(6, 20)
        rows.append({"case_id": f"C-{i + 1:02d}", "interval_months": intervals[i], "violent_death": violent[i],
                     "age_first_spoke_months": max(18, round(rnd.gauss(30 if violent[i] else 34, 5))),
                     "statements": statements,
                     "verified": max(1, min(statements, round(statements * rnd.uniform(0.4, 0.8)))),
                     "recorded_before_identification": 1 if rnd.random() < 0.45 else 0})
    return rows


def fits(r) -> bool:
    """A seed is kept when the data tell a story of their own: r below zero but weaker than the paper's,
    no real difference before and after identification, and nothing that rounds to the paper's figures."""
    shares = (r["verified_share_before"], r["verified_share_after"])
    return (-0.38 < r["r_violent_age"] < -0.2 and abs(r["welch_t"]) < 1.5 and round(r["welch_t"], 2) != 2.95
            and all(round(s, 2) != PUBLISHED["violent_share"] for s in shares)
            and round(r["r_violent_age"], 2) != PUBLISHED["r_violent_age"])


def corrected_manuscript(results: dict) -> str:
    return f"""# Violent death and early speaking, re-analysed (a made-up manuscript for this demo, corrected)

The original study reported that 26 of 40 cases (65%) followed a violent death [@example2099, p. 102].
In the archive's data, {results['violent_count']} of {results['n']} cases ({results['violent_share'] * 100:.1f}%) followed a violent death [@analysis2096].
The study reported that “The median interval between the death and the birth was 15 months” [@example2099, p. 102].
In the re-analysis, r = {results['r_violent_age']:.2f} [@analysis2096].
The study had reported a stronger correlation [@example2099, p. 102].
In the first interview the child said “she lived by the mill”, before the family was identified.
Statements recorded before the identification were verified about as often as later ones ({results['verified_share_before'] * 100:.0f}% and {results['verified_share_after'] * 100:.0f}%; t = {results['welch_t']:.2f}) [@analysis2096].
An earlier survey found that children “described the house in detail” [@sample2098].
""".replace("r = -", "r = −").replace("t = -", "t = −")


def research() -> dict:
    analyse = analysis()
    seed = next(s for s in range(2099, 4099) if fits(analyse(cases(s))))
    rows = cases(seed)
    results = analyse(rows)
    table(RESEARCH / "data" / "coded.csv", list(rows[0]), [list(r.values()) for r in rows])
    pdf(RESEARCH / "papers" / "example2099.pdf", PAPER, 11)
    write(RESEARCH / "papers" / "sample2098.txt", "Notes on an earlier survey (made up for this demo).\n"
          "Children described the house in detail.\n")
    table(RESEARCH / "sources.csv", ["id", "title", "page", "path"], [
        ("example2099", "Death and memory in forty cases", "101-103", "papers/example2099.pdf"),
        ("sample2098", "Notes on an earlier survey", "", "papers/sample2098.txt"),
        ("older2097", "An older survey (no file kept)", "", "")])
    write(RESEARCH / "preregistration.txt", "PREREGISTRATION (a made-up plan for this demo), 1 May 2099\n"
          "Data: data/coded.csv, forty coded cases from the archive, unchanged.\n"
          "H1. A violent death goes with an earlier age at which the child first spoke of it: r below zero.\n"
          "H2. Statements recorded before the identification are verified as often as those recorded after.\n"
          "Analysis: analysis.py, reporting n, the number and share of violent deaths, the median interval, r, and Welch's t.\n")
    write(RESEARCH / "case-C-07" / "memo-identification.txt", "Memo (made up for this demo)\n"
          "On 9 April 1987 the team identified a family by the mill whose son, Ash, had died in 1979.\n")
    write(RESEARCH / "manuscript-1.md", """# Violent death and early speaking, re-analysed (a made-up manuscript for this demo, with problems on purpose)

The original study reported that 26 of 40 cases (65%) followed a violent death [@example2099, p. 102].
In the archive's data, 65% of the cases followed a violent death.
The study found that “the median interval was 15 months” [@example2099, p. 103].
In the re-analysis, r = −.41.
The child said “she lived by the mill and had a sister called Ash.”
Statements recorded before the identification were verified as often as later ones (t = 2.95).
Earlier surveys agree [@ghost2096].
""")
    write(RESEARCH / "manuscript-2.md", corrected_manuscript(results))

    with tempfile.TemporaryDirectory() as tmp:
        notes = make_pdf(Path(tmp) / "notes.pdf", [NOTES], font_size=26)
        png = RESEARCH / "case-C-07" / "notes-1987-03-02.png"
        png.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["sips", "-s", "format", "png", str(notes), "--out", str(png)], check=True, capture_output=True)
    return {"seed": seed, **results}


def main():
    r = research()
    print("made the research archive's records; its data (seed "
          f"{r['seed']}): n {r['n']}, {r['violent_count']} violent ({r['violent_share']:.1%}), median {r['median_interval']:g} months, "
          f"r {r['r_violent_age']:+.2f}, t {r['welch_t']:+.2f}, verified {r['verified_share_before']:.0%} before and "
          f"{r['verified_share_after']:.0%} after")


if __name__ == "__main__":
    main()
