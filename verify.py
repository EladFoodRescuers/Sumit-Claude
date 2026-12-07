"""Read-only smoke test against the real SUMIT API. Issues nothing.

Usage (with the same environment variables as the server):
    python verify.py
"""

from datetime import date, timedelta

from sumit_client import PAYMENT_REQUEST_TYPE, SumitClient

s = SumitClient()
print("Customers:", len(s.list_customers()))
print("Products:", [i.get("Name") for i in s.list_items()][:10])
docs = s.list_documents(date.today() - timedelta(days=30), date.today())
print("Documents in the last 30 days:", len(docs))
if docs:
    print("Field names on a document:", sorted(docs[0].keys()))
    print("Document types seen:", sorted({d.get("Type") for d in docs}, key=str))
print("SUMIT_PAYMENT_REQUEST_TYPE =", PAYMENT_REQUEST_TYPE or "NOT SET")
