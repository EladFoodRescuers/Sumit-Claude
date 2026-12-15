"""Minimal monday.com client, used only for the "לידים ואירועים" board."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

BOARD_ID = 5101944539  # לידים ואירועים
COL_READY = "boolean_mkmk468y"       # מוכן לדרישת תשלום
COL_SENT = "boolean"                 # נשלחה ללקוח.ה?
COL_PAID = "boolean_mkt57g6g"        # בוצע תשלום?
COL_DOC_NUMBER = "text_mm6v7fqk"     # מס׳ ד״ת
COL_DOC_FILE = "file_mkw46b7c"       # קובץ דרישת תשלום
COL_PRICE = "numbers"                # הכנסה ברוטו
COL_EMAIL = "email_mm79a88e"         # Email
COL_ORG = "text3"                    # גוף/ארגון

API = "https://api.monday.com/v2"


class MondayError(RuntimeError):
    pass


class MondayClient:
    def __init__(self) -> None:
        token = os.environ.get("MONDAY_API_TOKEN")
        if not token:
            raise MondayError("Missing environment variable MONDAY_API_TOKEN")
        self.http = httpx.Client(
            timeout=60, headers={"Authorization": token, "API-Version": "2024-10"}
        )

    def _gql(self, query: str, variables: dict[str, Any] | None = None) -> dict:
        r = self.http.post(API, json={"query": query, "variables": variables or {}})
        r.raise_for_status()
        data = r.json()
        if data.get("errors"):
            raise MondayError(str(data["errors"]))
        return data["data"]

    def get_event(self, item_id: int) -> dict:
        q = """query ($id: [ID!]) { items(ids: $id) { id name board { id }
                 column_values { id text value } } }"""
        items = self._gql(q, {"id": [item_id]})["items"]
        if not items:
            raise MondayError(f"monday item {item_id} not found")
        item = items[0]
        cols = {c["id"]: c for c in item["column_values"]}

        def checked(col: str) -> bool:
            v = cols.get(col, {}).get("value")
            return bool(v and json.loads(v).get("checked") in (True, "true"))

        return {
            "id": int(item["id"]),
            "name": item["name"],
            "board_id": int(item["board"]["id"]),
            "ready": checked(COL_READY),
            "sent": checked(COL_SENT),
            "paid": checked(COL_PAID),
            "doc_number": (cols.get(COL_DOC_NUMBER, {}).get("text") or "").strip(),
            "price": cols.get(COL_PRICE, {}).get("text") or "",
            "email": (cols.get(COL_EMAIL, {}).get("text") or "").strip(),
            "org": cols.get(COL_ORG, {}).get("text") or "",
        }

    def mark_sent(self, item_id: int, doc_number: str) -> None:
        q = """mutation ($b: ID!, $i: ID!, $v: JSON!) {
                 change_multiple_column_values(board_id: $b, item_id: $i, column_values: $v) { id } }"""
        values = {COL_DOC_NUMBER: doc_number, COL_SENT: {"checked": "true"}}
        self._gql(q, {"b": BOARD_ID, "i": item_id, "v": json.dumps(values)})

    def attach_pdf(self, item_id: int, filename: str, pdf: bytes) -> None:
        query = (
            'mutation ($file: File!) { add_file_to_column (item_id: %d, '
            'column_id: "%s", file: $file) { id } }' % (item_id, COL_DOC_FILE)
        )
        r = self.http.post(
            API + "/file",
            data={"query": query},
            files={"variables[file]": (filename, pdf, "application/pdf")},
        )
        r.raise_for_status()
        if r.json().get("errors"):
            raise MondayError(str(r.json()["errors"]))


    def get_asset_file(self, asset_id: int) -> tuple[str, bytes]:
        """Download a file stored in monday (an asset), e.g. a payment-request PDF in a
        file column. Read-only."""
        q = "query ($ids: [ID!]!) { assets(ids: $ids) { id name public_url } }"
        assets = self._gql(q, {"ids": [asset_id]})["assets"]
        if not assets or not assets[0].get("public_url"):
            raise MondayError(f"monday file {asset_id} not found")
        r = httpx.get(assets[0]["public_url"], timeout=60, follow_redirects=True)
        r.raise_for_status()
        return assets[0]["name"], r.content

