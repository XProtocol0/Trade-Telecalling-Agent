"""Can we tell which language a retailer is speaking, when we don't know in advance?

    .venv/bin/python -m evals.run_language_id_eval              # all cached test sentences
    .venv/bin/python -m evals.run_language_id_eval --mismatch 2 # also 2 per language with a wrong hint

Uses the Phase 2 test sentences already spoken by Bulbul (evals/audio/tts, 8 kHz). For each:
1. Saaras v4 with no language hint ("unknown"): the language it reports, and the language our
   script check (agent.languages.script_language) reads from its transcript.
2. With --mismatch N: N sentences per non-Hindi language sent with a Hindi hint, as if the
   workbook wrongly said Hindi. Does the transcript still show the real language?

Results go to evals/results/langid-<time>/. Cost: Saaras ₹0.49 per audio minute.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime

import httpx

from agent.languages import from_stt_code, script_language
from evals.llm_cases import CASES, DEFERRED_LANGS
from evals.run_stt_eval import RESULTS_DIR, SARVAM, _post, _sarvam_key, _seconds, audio_for, spoken_language


def saaras(client: httpx.Client, path, language_code: str) -> dict:
    with open(path, "rb") as fh:
        r = _post(client, f"{SARVAM}/speech-to-text", headers={"api-subscription-key": _sarvam_key()},
                  data={"model": "saaras:v4", "mode": "codemix", "language_code": language_code},
                  files={"file": (path.name, fh)})
    return r.json()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mismatch", type=int, default=0, help="sentences per language to send with a wrong (Hindi) hint")
    ap.add_argument("--langs")
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    cases = [c for c in CASES if (c["language"] in args.langs.split(",") if args.langs
                                  else c["language"] not in DEFERRED_LANGS)]
    out = RESULTS_DIR / f"langid-{datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    rows, seconds = [], 0.0
    mismatch_left = defaultdict(lambda: args.mismatch)
    with httpx.Client(timeout=60) as client:
        for case in cases:
            path = audio_for(case)
            if path is None:
                continue
            truth = spoken_language(case)
            seconds += _seconds(path) or 0
            r = saaras(client, path, "unknown")
            said = r.get("transcript", "")
            script, sure = script_language(said)
            row = {"case_id": case["id"], "truth": truth, "mode": "auto",
                   "saaras_code": r.get("language_code"), "saaras_language": from_stt_code(r.get("language_code")),
                   "saaras_probability": r.get("language_probability"),
                   "script_language": script, "script_sure": sure, "transcript": said}
            rows.append(row)
            print(f"{case['id']:<28} {truth:<10} saaras={row['saaras_language']!s:<10} script={script!s:<9} {said[:60]}")
            if truth not in ("Hindi", "English") and mismatch_left[truth] > 0:
                mismatch_left[truth] -= 1
                seconds += _seconds(path) or 0
                r = saaras(client, path, "hi-IN")
                said = r.get("transcript", "")
                script, sure = script_language(said)
                rows.append({"case_id": case["id"], "truth": truth, "mode": "hint=Hindi",
                             "saaras_code": r.get("language_code"), "script_language": script,
                             "script_sure": sure, "transcript": said})
                print(f"{'  (Hindi hint)':<28} {truth:<10} script={script!s:<9} {said[:60]}")
    (out / "results.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                       encoding="utf-8")
    summary = summarise(rows, seconds)
    (out / "summary.md").write_text(summary, encoding="utf-8")
    print(summary)
    print(f"Results: {out}")


def summarise(rows: list[dict], seconds: float) -> str:
    auto = [r for r in rows if r["mode"] == "auto"]
    by_lang: dict[str, Counter] = defaultdict(Counter)
    for r in auto:
        c = by_lang[r["truth"]]
        c["n"] += 1
        c["saaras"] += r["saaras_language"] == r["truth"]
        c["script"] += r["script_language"] == r["truth"]
        # What the agent does: Saaras's answer if it gives one, else the script's.
        c["either"] += (r["saaras_language"] or r["script_language"]) == r["truth"]
    lines = ["# Language identification without a hint", "",
             f"{len(auto)} sentences, {seconds / 60:.1f} audio minutes (about ₹{seconds / 60 * 0.49:.1f}).", "",
             "| Language | Sentences | Saaras reports it | Script of the transcript shows it | Combined |",
             "|---|---|---|---|---|"]
    tot = Counter()
    for lang in sorted(by_lang):
        c = by_lang[lang]
        tot.update(c)
        lines.append(f"| {lang} | {c['n']} | {c['saaras']} | {c['script']} | {c['either']} |")
    lines.append(f"| **All** | {tot['n']} | {tot['saaras']} | {tot['script']} | {tot['either']} |")
    wrong = [r for r in auto if (r["saaras_language"] or r["script_language"]) != r["truth"]]
    if wrong:
        lines += ["", "## Misidentified", ""]
        lines += [f"- {r['case_id']} ({r['truth']}): Saaras {r['saaras_code']}, script "
                  f"{r['script_language']}: {r['transcript']}" for r in wrong]
    hinted = [r for r in rows if r["mode"] == "hint=Hindi"]
    if hinted:
        lines += ["", "## Wrong hint (told Hindi)", "",
                  "| Sentence | Really | Script of the transcript | Transcript |", "|---|---|---|---|"]
        lines += [f"| {r['case_id']} | {r['truth']} | {r['script_language']} | {r['transcript'][:70]} |"
                  for r in hinted]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
