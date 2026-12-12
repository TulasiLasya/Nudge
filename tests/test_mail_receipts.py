"""Credential-free fixtures for the opt-in receipt-window transport."""
import hashlib
import io
import json
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit

from nudge.connectors import (
    GRAPH_INBOX,
    MAIL_METADATA_HEADERS,
    ConnectorError,
    ConnectorRateLimit,
    Connectors,
    MailWindowIncomplete,
)

START = datetime(2026, 12, 12, 9, tzinfo=timezone.utc).timestamp()
END = START + 3600

def gmail_meta(ident, seconds, **kw):
    return {"id": ident, "internalDate": str(int(seconds * 1000)), **kw}

def graph(ident, epoch, **kw):
    stamp = datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"id":ident, "receivedDateTime":stamp, **kw}

class Fixture:
    def __init__(self, payloads):
        self.payloads = iter(payloads)
        self.calls = []
    def open(self, request, timeout):
        self.calls.append((request, timeout))
        value = next(self.payloads)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value(request)
        return io.BytesIO(json.dumps(value).encode())

class ReceiptWindows(unittest.TestCase):
    def client(self, *payloads, tokens=None):
        self.fixture = Fixture(payloads)
        return Connectors({}, opener=self.fixture, tokens=tokens or (lambda name:"mock-"+name),
                          clock=lambda:datetime.fromtimestamp(END, timezone.utc))

    def qs(self, i):
        return parse_qs(urlsplit(self.fixture.calls[i][0].full_url).query)

    def continuation(self, request, **extra):
        query = parse_qs(urlsplit(request.full_url).query)
        query.update({"$skip":["25"], **extra})
        return "https://graph.microsoft.com" + GRAPH_INBOX + "?" + urlencode(query, doseq=True)

    def test_gmail_exact_window_stable_ids_metadata_only(self):
        hs = [{"name":"Subject","value":"<b>Course work</b>"},
              {"name":"From","value":"University Office <faculty@example.edu>"},
              {"name":"List-ID","value":"Course List <course.example.edu>"},
              {"name":"List-Unsubscribe","value":"<https://example.net/from-private-message>"}]
        c = self.client(
            {"messages":[{"id":"b"},{"id":"a"}],"nextPageToken":"opaque%2b="},
            {"messages":[{"id":"a"},{"id":"c"},{"id":"d"}]},
            gmail_meta("a", START, labelIds=["IMPORTANT","CATEGORY_PROMOTIONS"],
                       payload={"headers":hs, "body":{"data":"unrequested body"}}),
            gmail_meta("b", START+22.5),
            gmail_meta("c", END), gmail_meta("d", START-0.001))
        a, b = c.fetch_mail_since("gmail", START, END)
        self.assertEqual((a["id"], b["id"]), ("gmail:a", "gmail:b"))
        self.assertEqual(a["received_epoch"], START)
        self.assertEqual(b["received_epoch"], START+22.5)
        self.assertEqual(a["sender_name"], "University Office")
        self.assertEqual(a["sender_email"], "faculty@example.edu")
        self.assertEqual(a["subject"], "Course work")
        self.assertEqual(a["list_id"], "course.example.edu")
        self.assertTrue(a["is_promotion"] and a["is_bulk"] and a["is_important"])
        self.assertTrue(a["has_list_unsubscribe"])
        self.assertEqual(a["detail"], "")
        self.assertNotIn("private-message", json.dumps(a))
        self.assertNotIn("unrequested body", json.dumps(a))
        self.assertEqual(self.qs(0)["labelIds"],["INBOX"])
        self.assertEqual(self.qs(0)["q"],[f"after:{int(START)-1} before:{int(END)+1}"])
        self.assertEqual(self.qs(1)["pageToken"],["opaque%2b="])
        for i, (req, timeout) in enumerate(self.fixture.calls):
            self.assertEqual(req.method, "GET")
            self.assertLessEqual(timeout, 8)
            self.assertEqual(req.get_header("Authorization"), "Bearer mock-gmail")
            if i >= 2:
                self.assertEqual(self.qs(i)["format"], ["metadata"])
                self.assertEqual(self.qs(i)["metadataHeaders"], list(MAIL_METADATA_HEADERS))
                self.assertNotRegex(self.qs(i)["fields"][0], r"body|snippet|attachment")

    def test_gmail_empty_response_and_default_upper_bound(self):
        c = self.client({})
        self.assertEqual(c.fetch_mail_since("gmail", START), [])
        self.assertIn(f"before:{int(END)+1}", self.qs(0)["q"][0])

    def test_gmail_cap_loop_and_bad_receipt_never_return_partial_rows(self):
        cases = [
            [{"messages":[{"id":"a"}], "nextPageToken":str(i)} for i in range(4)],
            [{"nextPageToken":"repeat"}, {"nextPageToken":"repeat"}],
            [{"messages":[{"id":"valid"}]}, {"id":"valid","internalDate":"unavailable"}],
            [{"messages":[{"id":"valid"}]}, gmail_meta("wrong",START)],
        ]
        for payloads in cases:
            with self.subTest(case=payloads):
                c = self.client(*payloads)
                with self.assertRaises(MailWindowIncomplete):
                    c.fetch_mail_since("gmail",START,END)
                self.assertEqual(len(self.fixture.calls),len(payloads))

    def test_outlook_immutable_header_on_every_page_filter_and_original_url(self):
        message_a = graph("stableA+/=" , START, subject=" <b>Exam</b> ",
            **{"from":{"emailAddress":{"address":"outreach@example.edu","name":"Registrar"}},
               "webLink":"https://outlook.office.com/mail/inbox/item",
               "bodyPreview":"unrequested",
               "importance":"high",
               "internetMessageHeaders":[{"name":"Precedence","value":"bulk"},
                                         {"name":"List-Unsubscribe","value":"<mailto:private@example.edu>"}]})
        c = self.client(lambda req: {"value":[message_a], "@odata.nextLink":self.continuation(req)},
                        {"value":[message_a, graph("stableB==",END-1), graph("newWindow",END),
                                  graph("oldWindow",START-1)]})
        a, b = c.fetch_mail_since("outlook", START, END)
        self.assertEqual(len(self.fixture.calls), 2)
        self.assertEqual(a["id"], "outlook:"+hashlib.sha256(b"stableA+/=").hexdigest())
        self.assertEqual(b["id"], "outlook:"+hashlib.sha256(b"stableB==").hexdigest())
        self.assertEqual(a["sender_email"], "outreach@example.edu")
        self.assertEqual(a["sender_name"], "Registrar")
        self.assertEqual(a["title"], "Exam")
        self.assertEqual(a["url"], "https://outlook.office.com/mail/inbox/item")
        self.assertTrue(a["is_bulk"] and a["is_important"])
        self.assertFalse(a["is_promotion"])
        self.assertNotIn("unrequested", json.dumps(a))
        self.assertNotIn("private@example.edu", json.dumps(a))
        self.assertEqual(self.qs(0)["$orderby"],["receivedDateTime asc"])
        self.assertIn("receivedDateTime ge 2026-12-12T09:00:00Z", self.qs(0)["$filter"][0])
        self.assertIn("receivedDateTime lt 2026-12-12T10:00:00Z", self.qs(0)["$filter"][0])
        self.assertNotRegex(self.qs(0)["$select"][0],r"body|attachment")
        self.assertEqual(self.qs(1)["$skip"],["25"])
        for req, _ in self.fixture.calls:
            self.assertEqual(req.method,"GET")
            self.assertEqual(req.get_header("Prefer"),'IdType="ImmutableId"')
            self.assertEqual(req.get_header("Authorization"),"Bearer mock-outlook")

    def test_outlook_disallows_bad_pagination_host_query_and_credentials(self):
        cases = [
            lambda req: "https://evil.example/x?%24skip=25",
            lambda req: self.continuation(req).replace("graph.microsoft.com","user@graph.microsoft.com"),
            lambda req: self.continuation(req).replace("/mailFolders/inbox/messages","/messages"),
            lambda req: self.continuation(req, **{"$select":["id,subject,body"]}),
            lambda req: self.continuation(req, **{"$expand":["attachments"]}),
            lambda req: self.continuation(req, **{"$filter":["receivedDateTime ge 2000-01-01T00:00:00Z"]}),
        ]
        for bad in cases:
            with self.subTest(candidate=bad):
                c = self.client(lambda req:{"value":[graph("valid",START)],"@odata.nextLink":bad(req)})
                with self.assertRaisesRegex(MailWindowIncomplete,"invalid inbox continuation"):
                    c.fetch_mail_since("outlook", START, END)
                self.assertEqual(len(self.fixture.calls),1)

    def test_mail_windows_fail_on_missing_token_invalid_range_and_provider_throttle(self):
        for s, u in [(START,START),(False, END),(float("nan"),END),(0,10**250)]:
            c = self.client()
            with self.assertRaisesRegex(ConnectorError,"receipt window"):
                c.fetch_mail_since("gmail",s,u)
            self.assertFalse(self.fixture.calls)
        c = self.client(tokens=lambda _:None)
        with self.assertRaisesRegex(ConnectorError,"not authenticated"):
            c.fetch_mail_since("outlook", START, END)
        self.assertFalse(self.fixture.calls)
        c = self.client(HTTPError("https://bad",429,"secret",{},io.BytesIO()))
        with self.assertRaises(ConnectorRateLimit):
            c.fetch_mail_since("outlook",START,END)

    def test_outlook_refuses_naive_timestamp_and_no_unknown_host_links(self):
        c = self.client({"value":[{"id":"valid","receivedDateTime":"2026-12-12T09:00:00"}]})
        with self.assertRaises(MailWindowIncomplete):
            c.fetch_mail_since("outlook",START,END)
        c = self.client({"value":[graph("valid",START,webLink="https://mail.google.com/mail/u/0/")]})
        self.assertEqual(c.fetch_mail_since("outlook",START,END)[0]["url"],"")

    def test_no_read_flag_or_mail_body_access_in_window_transport(self):
        c = self.client({"value":[]})
        self.assertEqual(c.fetch_mail_since("outlook",START,END),[])
        self.assertNotIn("isRead", self.qs(0)["$filter"][0])
        self.assertEqual(self.fixture.calls[0][0].method,"GET")
