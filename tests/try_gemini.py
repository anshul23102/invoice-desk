"""One real Gemini call on one invoice. Usage: .venv313/bin/python tests/try_gemini.py invoices/<file>.pdf"""
import json, os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from app import config, llm_reader, reading
f = sys.argv[1]
print("providers:", llm_reader._providers())
t = time.time()
try:
    ex = llm_reader.read(f, reading.triage(f)["n_pages"])
except llm_reader.ReaderError as e:
    print("ERROR:", e); sys.exit(1)
ex.pop("evidence", None)
print(f"{time.time() - t:.1f}s via {llm_reader.LAST_MODEL}")
print(json.dumps({k: v for k, v in ex.items() if v not in (None, [], False)}, indent=1)[:1800])
