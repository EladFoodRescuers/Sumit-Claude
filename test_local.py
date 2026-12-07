"""Offline test: real MCP server over HTTP, fake SUMIT + monday underneath."""

import asyncio
import json
import os
import threading
import time
from datetime import date

os.environ.update(MCP_PATH_SECRET="x" * 32, PORT="8765", SUMIT_COMPANY_ID="1",
                  SUMIT_API_KEY="k", MONDAY_API_TOKEN="t")

import server  # noqa: E402


class FakeSumit:
    def __init__(self):
        self.created = []

    def find_customers(self, name=None, email=None):
        allc = [{"ID": 1, "Name": "חברת אלפא בע\"מ", "EmailAddress": "dana@alpha.co.il"},
                {"ID": 2, "Name": "חברת אלפא", "EmailAddress": "old@alpha.co.il"}]
        return [c for c in allc if (name and name in c["Name"]) or (email and email == c["EmailAddress"])]

    def _unused(self):
        return [{"ID": 1, "Name": "חברת אלפא בע\"מ", "EmailAddress": "dana@alpha.co.il"},
                {"ID": 2, "Name": "חברת אלפא", "EmailAddress": "old@alpha.co.il"}]

    def list_items(self):
        return [{"ID": 50, "Name": "סדנת בישול", "Price": 4500}]

    def list_documents(self, a, b):
        return [{"DocumentID": 7, "DocumentNumber": 1001, "Type": 9, "Date": "2026-10-01",
                 "CustomerID": 2, "CustomerName": "חברת אלפא", "DocumentValue": 3000,
                 "Description": "סדנת בישול"}]

    def create_customer(self, name, email):
        return {"CustomerID": 99}

    def create_and_send_payment_request(self, **kw):
        self.created.append(kw)
        return {"DocumentID": 8, "DocumentNumber": 1002}

    def get_pdf(self, i):
        return b"%PDF-1.4"


class FakeMonday:
    def __init__(self):
        self.events = {
            1: dict(id=1, name="סדנה", board_id=5101944539, ready=True, sent=False, paid=False,
                    doc_number="", price="4500", email="dana@alpha.co.il", org="אלפא"),
            2: dict(id=2, name="נשלח", board_id=5101944539, ready=True, sent=True, paid=False,
                    doc_number="999", price="3000", email="old@alpha.co.il", org="אלפא"),
        }
        self.calls = []

    def get_event(self, i):
        return self.events[i]

    def attach_pdf(self, i, f, b):
        self.calls.append(("pdf", i, f))

    def mark_sent(self, i, n):
        self.calls.append(("sent", i, n))


server._sumit, server._monday = FakeSumit(), FakeMonday()
threading.Thread(target=server.mcp.run, kwargs={"transport": "streamable-http"}, daemon=True).start()
time.sleep(2)


async def main():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    import httpx
    bad = httpx.post("http://127.0.0.1:8765/mcp", json={})
    print("wrong path ->", bad.status_code)

    async with streamablehttp_client(f"http://127.0.0.1:8765/{'x'*32}/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("tools:", [t.name for t in (await s.list_tools()).tools])

            async def call(tool, **a):
                res = await s.call_tool(tool, a)
                return [json.loads(c.text) for c in res.content] if len(res.content) > 1 else json.loads(res.content[0].text)

            print("find:", await call("sumit_find_customers", name="אלפא"))
            print("search 3000:", await call("sumit_search_documents", amount=3000))
            print("already sent:", await call("sumit_send_payment_request", monday_item_id=2,
                  customer_id=2, customer_email="old@alpha.co.il", free_text="x",
                  item_id=50, price=3000))
            print("wrong price:", await call("sumit_send_payment_request", monday_item_id=1,
                  customer_id=1, customer_email="dana@alpha.co.il", free_text="x",
                  item_id=50, price=4000))
            print("ok:", await call("sumit_send_payment_request", monday_item_id=1,
                  customer_id=1, customer_email="dana@alpha.co.il",
                  free_text="סדנת בישול קבוצתית בבית מצילות המזון", item_id=50, price=4500))
            print("monday calls:", server._monday.calls)
            print("sumit created date:", server._sumit.created[0]["doc_date"])

asyncio.run(main())
