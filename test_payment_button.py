"""Guards the credit-card button: a payment request must be e-mailed with
SendAsPaymentRequest=True, otherwise SUMIT sends it as a plain document.
Runs in the Render build (render.yaml), so a version that breaks this is not deployed.
Talks to a fake SUMIT; issues nothing."""

import json
import os
from datetime import date

os.environ.update(SUMIT_COMPANY_ID="1", SUMIT_API_KEY="k")

import httpx  # noqa: E402
from sumit_client import SumitClient  # noqa: E402

sent = []


def fake_sumit(request):
    sent.append(json.loads(request.content))
    return httpx.Response(200, json={"Status": 0, "Data": {"DocumentID": 1, "DocumentNumber": 1}})


client = SumitClient()
client.http = httpx.Client(base_url="https://sumit.test", transport=httpx.MockTransport(fake_sumit))
client.create_and_send_payment_request(
    customer_id=1, email="a@b.co", free_text="x", item_id=1, price=1, doc_date=date(2026, 1, 1))

assert len(sent) == 1
details = sent[0]["Details"]
assert details["Type"] == 13, "not a payment request"
assert details["SendByEmail"]["EmailAddress"] == "a@b.co"
assert details["SendByEmail"]["SendAsPaymentRequest"] is True, \
    "payment requests would be sent without the credit-card button"
assert details["Properties"] == {"פתיחת האפשרות לתשלום על המסמך": True}, \
    "the PDF would be sent without the credit-card button"
print("OK: payment requests are sent as payment requests (credit-card button)")
