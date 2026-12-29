"""python -m evals.opening_lines practice|test

Has the configured model write a line for each made-up business and shows what the check lets through.
The wording of the prompt was settled on the practice set. The test set was run once, after that.
"""
import csv
import json
import sys
import time
from pathlib import Path

from lifecycle import config
from lifecycle.content import check_line, clean, llm_writer

HERE = Path(__file__).resolve().parent


def main() -> None:
    s = config.load()
    if not s.llm_model:
        sys.exit("Set LLM_BASE_URL and LLM_MODEL first")
    write = llm_writer(s.llm_base_url, s.llm_model, s.llm_api_key, s.company, s.about)
    name = sys.argv[1] if sys.argv[1:] in (["practice"], ["test"]) else sys.exit(__doc__)
    results, started = [], time.time()
    for contact in csv.DictReader((HERE / "contacts.csv").open(encoding="utf-8")):
        if contact.pop("set") != name or not clean(contact["about"], 200):
            continue
        line = write(contact)
        results.append({**contact, "line": line, "used": check_line(line, contact, s.company, s.avoid)})
        print("used   " if results[-1]["used"] else "dropped", line, flush=True)
    used = sum(r["used"] for r in results)
    print(f"\n{used} of {len(results)} lines used, the others fall back to the template. {(time.time() - started) / len(results):.1f} s each")
    (HERE / f"opening_lines_{name}.json").write_text(json.dumps({"model": s.llm_model, "used": used, "results": results}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
