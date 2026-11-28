"""MCP server: lets any MCP-capable agent (for example a Zamp digital employee) call Invoice Desk's decision engine as a tool.

Run (stdio):   .venv313/bin/python mcp_server.py
Config:        INVOICE_DESK_URL (default http://localhost:8780), INVOICE_DESK_API_KEY (if the server sets PS1_API_KEY)
Tools:         process_invoice, get_invoice_decision, list_review_queue, po_balances
The agent never gets a way to approve or pay: it can submit, read decisions and read balances. Approval stays with people in the UI.
"""
import os

import httpx
from mcp.server.mcpserver import MCPServer

BASE = os.environ.get("INVOICE_DESK_URL", "http://localhost:8780").rstrip("/")
HEAD = {"X-API-Key": os.environ["INVOICE_DESK_API_KEY"]} if os.environ.get("INVOICE_DESK_API_KEY") else {}
mcp = MCPServer("invoice-desk")


def _get(path):
    r = httpx.get(BASE + path, headers=HEAD, timeout=30)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def process_invoice(file_path: str) -> dict:
    """Submit an invoice file (PDF, photo, Word, Excel, e-mail...) from a local path and wait for the decision.
    Returns outcome (cleared | review | duplicate | failed), reason codes, the amounts read, and the next action."""
    with open(file_path, "rb") as f:
        r = httpx.post(BASE + "/api/v1/invoices", headers=HEAD, files={"file": (os.path.basename(file_path), f)}, data={"wait": "true"}, timeout=150)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def get_invoice_decision(run_id: str) -> dict:
    """Fetch the current decision for a previously submitted invoice run."""
    return _get(f"/api/v1/invoices/{run_id}")


@mcp.tool()
def list_review_queue() -> list:
    """Invoices waiting for a human decision, each with the specific question to resolve."""
    return _get("/api/v1/review-queue")


@mcp.tool()
def po_balances(po_number: str = "") -> list:
    """Remaining pre-tax balance per purchase-order line, optionally for one PO."""
    rows = _get("/api/balances")
    return [r for r in rows if not po_number or r["po_number"] == po_number]


if __name__ == "__main__":
    mcp.run()
