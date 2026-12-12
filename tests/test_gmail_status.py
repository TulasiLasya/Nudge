import io
import json
import unittest
from unittest.mock import Mock

from nudge.connectors import Connectors, ConnectorError

class GmailStatusTest(unittest.TestCase):
    def test_probe_uses_read_only_profile_and_requests_no_private_fields(self):
        opener=Mock()
        opener.open.return_value=io.BytesIO(json.dumps({"historyId":"123456"}).encode())
        connector=Connectors({},opener=opener,tokens=lambda source:"fixture-token")
        self.assertIs(connector.check_gmail(),True)
        request=opener.open.call_args.args[0]
        self.assertEqual(request.method,"GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.full_url,"https://gmail.googleapis.com/gmail/v1/users/me/profile?fields=historyId")

    def test_malformed_profile_does_not_claim_connection(self):
        opener=Mock()
        opener.open.return_value=io.BytesIO(b'{"historyId":null}')
        connector=Connectors({},opener=opener,tokens=lambda source:"fixture-token")
        with self.assertRaisesRegex(ConnectorError,"unrecognized"):
            connector.check_gmail()
