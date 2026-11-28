import sys, os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from app import reading
for f in sys.argv[1:]:
    print("=====", f)
    for p in range(1, reading.triage(f)["n_pages"] + 1):
        o = reading.ocr_page(f, p)
        print(f"-- page {p} conf {o['min_confidence']}")
        print("\n".join(o["lines"][:60]))
