"""SUMIT MCP connector for מצילות המזון.

Lets the bookkeeping agent run the "שליחת ד״ת ללקוחות" procedure end to end:
look up customers, products and past documents in SUMIT, create a customer,
issue + send a payment request, and record it on the monday event item.

Safety built into the server (not left to the agent):
- Only events on the "לידים ואירועים" board that are marked "מוכן לדרישת תשלום",
  not yet sent, not paid, and without a ד״ת number can be billed.
- The price must equal the event's "הכנסה ברוטו" in monday.
- The document date is always today (Israel time), set by the server.
- A SUMIT document for the same customer and amount in the last 180 days blocks
  issuing, unless the operator approved and a reason is given.
- The connector cannot delete or cancel anything.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import base64
import re

from mcp.server.fastmcp import FastMCP
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent
from mcp.server.transport_security import TransportSecuritySettings

from monday_client import BOARD_ID, MondayClient
from sumit_client import SumitClient, PDF_PAY_LINK

SECRET = os.environ.get("MCP_PATH_SECRET", "")
if len(SECRET) < 24:
    raise SystemExit("MCP_PATH_SECRET must be set to a random string of 24+ characters")

mcp = FastMCP(
    "sumit-foodrescuers",
    instructions=(
        "SUMIT (סאמיט) for מצילות המזון: payment requests (דרישות תשלום) to customers "
        "for events on the monday board 'לידים ואירועים'."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    streamable_http_path=f"/{SECRET}/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

_sumit: SumitClient | None = None
_monday: MondayClient | None = None


def sumit() -> SumitClient:
    global _sumit
    _sumit = _sumit or SumitClient()
    return _sumit


def monday() -> MondayClient:
    global _monday
    _monday = _monday or MondayClient()
    return _monday


def today_il() -> date:
    return datetime.now(ZoneInfo("Asia/Jerusalem")).date()


def pick(d: dict, *keys, default=None):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return default


def norm_doc(d: dict) -> dict:
    return {
        "document_id": pick(d, "DocumentID", "ID"),
        "number": pick(d, "DocumentNumber", "Number"),
        "type": pick(d, "Type", "DocumentType"),
        "date": str(pick(d, "Date", "DocumentDate", default=""))[:10],
        "customer_id": pick(d, "CustomerID", default=(d.get("Customer") or {}).get("ID")),
        "customer_name": pick(d, "CustomerName", default=(d.get("Customer") or {}).get("Name")),
        "customer_email": pick(d, "CustomerEmailAddress", "EmailAddress",
                               default=(d.get("Customer") or {}).get("EmailAddress")),
        "total": pick(d, "DocumentValue", "Total", "Amount"),
        "description": pick(d, "Description", default=""),
    }


def norm_customer(c: dict) -> dict:
    return {
        "customer_id": pick(c, "ID", "CustomerID"),
        "name": pick(c, "Name", default=""),
        "email": pick(c, "EmailAddress", "Email", default=""),
        "company_number": pick(c, "CompanyNumber", default=""),
    }


def _matches(text: str, query: str) -> bool:
    t, q = (text or "").lower(), query.lower().strip()
    return bool(q) and (q in t or all(w in t for w in q.split()))


# ------------------------------------------------------------------ tools ----
@mcp.tool()
def sumit_find_customers(name: str = "", email: str = "") -> list[dict]:
    """Search SUMIT customers: `name` matches any customer whose name contains it,
    `email` matches the exact address. Searches each one given and returns all
    matches: the customer list has many near-duplicates, so compare BOTH the name
    and the e-mail with what monday has before choosing one. Try a short, distinctive
    part of the name (e.g. without בע"מ)."""
    found: dict = {}
    if name.strip():
        for c in sumit().find_customers(name=name.strip()):
            found[c.get("ID")] = c
    if email.strip():
        for c in sumit().find_customers(email=email.strip()):
            found[c.get("ID")] = c
    return [norm_customer(c) for c in found.values()][:50]


@mcp.tool()
def sumit_list_products(query: str = "") -> list[dict]:
    """List SUMIT products/services (מוצר/שירות), optionally filtered by name."""
    items = [
        {"item_id": pick(i, "ID"), "name": pick(i, "Name", default=""),
         "price": pick(i, "Price", "UnitPrice")}
        for i in sumit().list_items()
    ]
    return [i for i in items if not query or _matches(i["name"], query)][:100]


@mcp.tool()
def sumit_search_documents(
    query: str = "", amount: float | None = None, days_back: int = 365
) -> list[dict]:
    """Search SUMIT income documents (payment requests, invoices, receipts) from
    the last `days_back` days by customer name/e-mail or description text, and/or
    by exact total amount. Use it (1) to check that the event was not already billed
    or paid, and (2) to see how past payment requests for similar events were worded
    and which product was used."""
    docs = map(norm_doc, sumit().list_documents(today_il() - timedelta(days=days_back), today_il()))
    out = []
    for d in docs:
        if query and not any(
            _matches(str(d[k] or ""), query) for k in ("customer_name", "customer_email", "description")
        ):
            continue
        if amount is not None and abs(float(d["total"] or 0) - amount) > 0.5:
            continue
        out.append(d)
    return sorted(out, key=lambda d: d["date"], reverse=True)[:50]


@mcp.tool()
def sumit_create_customer(name: str, email: str) -> dict:
    """Create a new SUMIT customer. Only when no existing customer matches both the
    company name and the e-mail in monday. Tell the operator you created one."""
    email = email.strip()
    existing = [norm_customer(c) for c in sumit().find_customers(email=email)]
    if existing:
        return {"created": False, "reason": "a customer with this e-mail already exists",
                "existing": existing}
    data = sumit().create_customer(name.strip(), email)
    return {"created": True, "customer_id": pick(data, "CustomerID", "ID"), "name": name, "email": email}


@mcp.tool()
def sumit_send_payment_request(
    monday_item_id: int,
    customer_id: int,
    customer_email: str,
    free_text: str,
    item_id: int,
    price: float,
    duplicate_override_reason: str = "",
) -> dict:
    """Issue a payment request (דרישת תשלום) in SUMIT for one monday event, send it
    to the customer with SUMIT's built-in e-mail, then record it on the monday item:
    PDF in "קובץ דרישת תשלום", the number in "מס׳ ד״ת", and V in "נשלחה ללקוח.ה?".

    free_text: one or two lines about the event (טקסט חופשי שיופיע על המסמך).
    item_id: an EXISTING SUMIT product/service (from sumit_list_products); this tool
    never creates products. price: the final price, equal to monday "הכנסה ברוטו".
    duplicate_override_reason: only if the operator explicitly approved issuing
    despite a matching earlier document; say what they approved.

    NEVER call this twice for the same event. If it returns issued=true with a
    monday error, the document WAS sent: report it, do not call again."""
    ev = monday().get_event(monday_item_id)
    problems = []
    if ev["board_id"] != BOARD_ID:
        problems.append("item is not on the 'לידים ואירועים' board")
    if not ev["ready"]:
        problems.append("'מוכן לדרישת תשלום' is not checked")
    if ev["sent"]:
        problems.append("'נשלחה ללקוח.ה?' is already checked")
    if ev["paid"]:
        problems.append("'בוצע תשלום?' is already checked")
    if ev["doc_number"]:
        problems.append(f"'מס׳ ד״ת' already holds {ev['doc_number']}")
    try:
        if abs(float(ev["price"]) - price) > 0.01:
            problems.append(f"price {price} differs from monday 'הכנסה ברוטו' ({ev['price']})")
    except ValueError:
        problems.append(f"monday 'הכנסה ברוטו' is not a number ({ev['price']!r})")
    if problems:
        return {"issued": False, "refused": problems, "event": ev}

    doc_date = today_il()
    dups = [
        d for d in map(norm_doc, sumit().list_documents(doc_date - timedelta(days=180), doc_date))
        if str(d["customer_id"]) == str(customer_id) and abs(float(d["total"] or 0) - price) <= 0.5
    ]
    if dups and not duplicate_override_reason.strip():
        return {"issued": False,
                "refused": ["SUMIT already has a document for this customer and amount "
                            "in the last 180 days; ask the operator"],
                "possible_duplicates": dups}

    data = sumit().create_and_send_payment_request(
        customer_id=customer_id, email=customer_email.strip(), free_text=free_text.strip(),
        item_id=item_id, price=price, doc_date=doc_date,
    )
    doc_id = pick(data, "DocumentID", "ID")
    number = str(pick(data, "DocumentNumber", "Number", default=""))
    result = {"issued": True, "sent_to": customer_email, "document_id": doc_id,
              "document_number": number, "date": doc_date.isoformat(),
              "monday_item_id": monday_item_id, "monday_errors": []}

    try:
        pdf = sumit().get_pdf(int(doc_id))
        result["pdf_has_card_button"] = PDF_PAY_LINK in pdf
        if PDF_PAY_LINK not in pdf:
            result["warning"] = ("the PDF was sent WITHOUT the credit-card button: "
                                 "tell the operator, do not send again")
        monday().attach_pdf(monday_item_id, f"{number or doc_id}.pdf", pdf)
    except Exception as e:  # document is already out: report, never retry the send
        result["monday_errors"].append(f"PDF upload failed: {e}")
    try:
        monday().mark_sent(monday_item_id, number)
    except Exception as e:
        result["monday_errors"].append(f"updating 'מס׳ ד״ת' / 'נשלחה ללקוח.ה?' failed: {e}")
    return result


def _pdf_result(filename: str, data: bytes, info: str) -> list:
    return [
        TextContent(type="text", text=f"{info} File: {filename} ({len(data)} bytes)."),
        EmbeddedResource(
            type="resource",
            resource=BlobResourceContents(
                uri=f"file:///{filename}", mimeType="application/pdf",
                blob=base64.b64encode(data).decode("ascii"),
            ),
        ),
    ]


@mcp.tool()
def sumit_get_document_pdf(document_number: int, days_back: int = 1500) -> list:
    """Get the PDF of an existing SUMIT document (e.g. payment request no. 1142) by
    its document number, as a file, so it can be attached to an e-mail draft. Read-only.
    If several documents share the number (different types), the payment request (type 13)
    is preferred."""
    docs = [norm_doc(d) for d in
            sumit().list_documents(today_il() - timedelta(days=days_back), today_il())]
    hits = [d for d in docs if str(d["number"]) == str(document_number)]
    if not hits:
        raise ValueError(f"No SUMIT document number {document_number} in the last {days_back} days")
    hits.sort(key=lambda d: str(d["type"]) != "13")
    doc = hits[0]
    data = sumit().get_pdf(int(doc["document_id"]))
    return _pdf_result(f"{document_number}.pdf", data,
                       f"SUMIT document {document_number} (type {doc['type']}, "
                       f"{doc['customer_name']}, {doc['total']}, {doc['date']}).")


@mcp.tool()
def monday_get_file(asset_id_or_url: str) -> list:
    """Download a file stored in monday (for example the payment-request PDF in the
    file column of 'לידים ואירועים' or of the collection board), as a file that can be
    attached to an e-mail draft. Pass the asset id or the file's monday URL
    (.../resources/<asset id>/<name>). Read-only."""
    m = re.search(r"resources/(\d+)", asset_id_or_url) or re.fullmatch(r"\s*(\d+)\s*", asset_id_or_url)
    if not m:
        raise ValueError("Pass a monday asset id or a monday file URL")
    name, data = monday().get_asset_file(int(m.group(1)))
    return _pdf_result(name, data, f"monday file {m.group(1)}.")


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
