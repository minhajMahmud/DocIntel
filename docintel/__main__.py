import argparse
import json
import sys

from . import extract

ap = argparse.ArgumentParser(prog="docintel", description="Extract a document into canonical elements + completeness report")
ap.add_argument("files", nargs="+")
ap.add_argument("-o", "--out", help="write full JSON here (default: stdout)")
ap.add_argument("--report-only", action="store_true")
a = ap.parse_args()
out = []
for f in a.files:
    d = extract(f).to_dict()
    out.append({"document": d["document"], "report": d["report"]} if a.report_only else d)
    rep = d["report"]
    print(f"{rep['file']}: {rep['status']} coverage={rep['coverage']} confidence={rep['confidence']}", file=sys.stderr)
data = json.dumps(out if len(out) > 1 else out[0], ensure_ascii=False, indent=1, default=str)
open(a.out, "w").write(data) if a.out else print(data)
