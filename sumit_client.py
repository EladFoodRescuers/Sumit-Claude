"""Thin client for the SUMIT (סאמיט) API.

Endpoints, fields and enum values checked against SUMIT's OpenAPI spec
(swagger.json, OpenAPI 3.1.2, server https://api.sumit.co.il), Dec 2026.
API key scopes needed: `accounting` + `customers` (no need for `full`).
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any

import httpx

BASE_URL = os.environ.get("SUMIT_BASE_URL", "https://api.sumit.co.il")

PATHS = {
    "document_create": "/accounting/documents/create/",
    "document_list": "/accounting/documents/list/",
    "document_pdf": "/accounting/documents/getpdf/",
    "customer_list": "/accounting/customers/list/",
    "customer_create": "/accounting/customers/create/",
    "item_list": "/accounting/incomeitems/list/",
}

# Accounting_Typed_DocumentType: PaymentRequest = 13
PAYMENT_REQUEST_TYPE = int(os.environ.get("SUMIT_PAYMENT_REQUEST_TYPE", "13"))

# Types that count as "already billed" in the duplicate check:
# Invoice 0, InvoiceAndReceipt 1, Receipt 2, ProformaInvoice 3, DonationReceipt 4, PaymentRequest 13
BILLED_TYPES = [
    int(x) for x in os.environ.get("SUMIT_BILLED_TYPES", "0,1,2,3,4,13").split(",") if x.strip()
]

PAGE = 1000  # SUMIT's maximum page size

# Checkbox on every SUMIT document: "the PDF gets a credit-card button". Documents made in
# SUMIT's own screens get it from the company default; documents made by the API do not.
PDF_PAY_BUTTON = "פתיחת האפשרות לתשלום על המסמך"  # property 590540037
PDF_PAY_LINK = b"pay.sumit.co.il"                  # the button's link inside the PDF


class SumitError(RuntimeError):
    pass


class SumitClient:
    def __init__(self) -> None:
        try:
            self.credentials = {
                "CompanyID": int(os.environ["SUMIT_COMPANY_ID"]),
                "APIKey": os.environ["SUMIT_API_KEY"],
            }
        except KeyError as e:
            raise SumitError(f"Missing environment variable {e}") from None
        self.http = httpx.Client(base_url=BASE_URL, timeout=60)

    # -- plumbing -----------------------------------------------------------
    def _post(self, key: str, body: dict[str, Any]) -> Any:
        r = self.http.post(PATHS[key], json={"Credentials": self.credentials, **body})
        r.raise_for_status()
        if "application/pdf" in r.headers.get("content-type", ""):
            return r.content
        data = r.json()
        if data.get("Status") != 0:  # 0 Success, 1 BusinessError, 2 TechnicalError
            raise SumitError(
                data.get("UserErrorMessage") or data.get("TechnicalErrorDetails") or str(data)
            )
        return data.get("Data") or {}

    def _paged(self, key: str, list_field: str, body: dict[str, Any]) -> list[dict]:
        out: list[dict] = []
        start = 0
        while True:
            data = self._post(key, {**body, "Paging": {"StartIndex": start, "PageSize": PAGE}})
            page = data.get(list_field) or []
            out.extend(page)
            if not data.get("HasNextPage") or not page:
                return out
            start += len(page)

    # -- reads --------------------------------------------------------------
    def list_documents(self, date_from: date, date_to: date) -> list[dict]:
        return self._paged("document_list", "Documents", {
            "DocumentTypes": BILLED_TYPES or None,
            "DateFrom": date_from.isoformat(),
            "DateTo": date_to.isoformat(),
            "IncludeDrafts": False,
        })

    def find_customers(self, name: str | None = None, email: str | None = None) -> list[dict]:
        """Name = 'contains'; EmailAddress = exact match (SUMIT-side filters)."""
        body: dict[str, Any] = {}
        if name:
            body["Name"] = name
        if email:
            body["EmailAddress"] = email
        return self._paged("customer_list", "Customers", body)

    def list_items(self) -> list[dict]:
        return self._paged("item_list", "IncomeItems", {})

    def get_pdf(self, document_id: int) -> bytes:
        data = self._post("document_pdf", {"DocumentID": document_id, "Original": True})
        if not isinstance(data, (bytes, bytearray)):
            raise SumitError("SUMIT did not return a PDF")
        return bytes(data)

    # -- writes -------------------------------------------------------------
    def create_customer(self, name: str, email: str) -> dict:
        return self._post("customer_create", {"Details": {"Name": name, "EmailAddress": email}})

    def create_and_send_payment_request(
        self, *, customer_id: int, email: str, free_text: str, item_id: int,
        price: float, doc_date: date,
    ) -> dict:
        """Creates a final PaymentRequest and queues SUMIT's own e-mail to the customer.
        Note (from SUMIT's docs): every call creates a new document; nothing de-duplicates."""
        return self._post("document_create", {
            "Details": {
                "Type": PAYMENT_REQUEST_TYPE,
                "Date": doc_date.isoformat(),
                "Customer": {"ID": customer_id},
                "Properties": {PDF_PAY_BUTTON: True},  # credit-card button in the PDF: keep True
                "Description": free_text,  # "טקסט חופשי שיופיע על המסמך"
                "SendByEmail": {"EmailAddress": email, "Original": True,
                                "SendAsPaymentRequest": False},  # keep False: subject with the document number; True uses another template
            },
            "Items": [{
                "Item": {"ID": item_id},   # existing product only: never creates one
                "Description": "",         # "תיאור חופשי": stays empty
                "Quantity": 1,
                "UnitPrice": price,
            }],
            "VATIncluded": True,           # the monday price is the final price to the customer
        })
