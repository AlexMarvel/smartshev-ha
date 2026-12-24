import unittest

from aiohttp import ClientSession, web
from support import API


class Response:
    def __init__(self, status, payload):
        self.status = status
        self.payload = payload

    async def read(self):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class Session:
    def __init__(self, status, payload):
        self.response = Response(status, payload)
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class Sequence:
    """Answers each request with the next scripted (status, payload)."""

    def __init__(self, *responses):
        self.responses = [Response(status, payload) for status, payload in responses]
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.responses.pop(0)


class CloudWriteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._poll = API.CLOUD_WRITE_POLL_SECONDS
        API.CLOUD_WRITE_POLL_SECONDS = 0
        self.addCleanup(setattr, API, "CLOUD_WRITE_POLL_SECONDS", self._poll)

    async def test_cloud_write_succeeds_only_after_gateway_confirmation(self):
        session = Sequence(
            (202, b'{"apiVersion":1,"ok":true,"commandId":7}'),
            (200, b'{"apiVersion":1,"status":"pending"}'),
            (200, b'{"apiVersion":1,"status":"delivered"}'),
            (200, b'{"apiVersion":1,"status":"completed"}'),
        )
        result = await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(result, {"ok": True, "commandId": 7})
        args, kwargs = session.calls[0]
        self.assertEqual(args, ("POST", "https://smartshev.pp.ua/api/v1/devices/SL-TEST/write"))
        self.assertEqual(kwargs["json"], {"key": "soc", "value": 56})
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer grant"})
        self.assertEqual(
            [call[0][1].rsplit("/", 2)[-2:] for call in session.calls[1:]],
            [["commands", "7"]] * 3,
        )

    async def test_cloud_write_reports_rejection_and_is_never_retried(self):
        failed = Sequence(
            (202, b'{"apiVersion":1,"ok":true,"commandId":8}'),
            (200, b'{"apiVersion":1,"status":"failed","error":"inverter rejected"}'),
        )
        with self.assertRaisesRegex(API.ShevLoggerConnectionError, "inverter rejected"):
            await API.ShevLoggerCloudApi(failed, "grant", "SL-TEST").async_write("soc", 56)

        busy = Sequence((409, b'{"error":"another inverter setting is still pending"}'))
        with self.assertRaisesRegex(API.ShevLoggerConnectionError, "still pending"):
            await API.ShevLoggerCloudApi(busy, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(len(busy.calls), 1)

        lost = Sequence((502, b""))
        with self.assertRaises(API.ShevLoggerConnectionError):
            await API.ShevLoggerCloudApi(lost, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(len(lost.calls), 1)

        viewer = Sequence((403, b'{"error":"control_required"}'))
        with self.assertRaises(API.ShevLoggerAuthError) as raised:
            await API.ShevLoggerCloudApi(viewer, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(raised.exception.reason, "control_required")


class LocalWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_write_waits_for_the_inverter_and_is_never_repeated(self):
        done = Sequence((200, b'{"ok":true,"key":"soc","value":56}'))
        result = await API.ShevLoggerApi(done, "192.168.1.20", "token").async_write("soc", 56)
        self.assertTrue(result["ok"])
        args, kwargs = done.calls[0]
        self.assertEqual(args, ("POST", "http://192.168.1.20/api/v1/write"))
        # The gateway may confirm a slow inverter for up to 45 s.
        self.assertGreater(kwargs["timeout"].total, 45)

        # The inverter may have taken the value even without a good reply.
        for status, body in ((400, b'{"ok":false,"error":"not confirmed"}'), (502, b"")):
            failed = Sequence((status, body), (200, b'{"ok":true}'))
            with self.assertRaises(API.ShevLoggerConnectionError):
                await API.ShevLoggerApi(failed, "192.168.1.20", "token").async_write("soc", 56)
            self.assertEqual(len(failed.calls), 1)

    async def test_reading_keeps_its_short_timeout_and_one_repeat(self):
        session = Sequence((502, b""), (200, b'{"apiVersion":1,"data":{}}'))
        delay = API.HTTP_RETRY_DELAY_SECONDS
        API.HTTP_RETRY_DELAY_SECONDS = 0
        self.addCleanup(setattr, API, "HTTP_RETRY_DELAY_SECONDS", delay)
        await API.ShevLoggerApi(session, "192.168.1.20", "token").async_get_state()
        self.assertEqual([call[1]["timeout"].total for call in session.calls],
                         [API.HTTP_REQUEST_TIMEOUT_SECONDS] * 2)


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_cloud_pairing_uses_https_and_does_not_retry_one_time_codes(self):
        session = Session(502, b'')
        client = API.ShevLoggerAccountLink(session)
        with self.assertRaises(API.ShevLoggerConnectionError):
            await client.async_poll_account_link("one-time-test-code")
        self.assertEqual(len(session.calls), 1)
        args, kwargs = session.calls[0]
        self.assertEqual(args, ("POST", "https://smartshev.pp.ua/api/v1/home-assistant/account-link/poll"))
        self.assertEqual(kwargs["json"], {"code": "one-time-test-code"})
        self.assertFalse(kwargs["allow_redirects"])

    async def test_real_http_rejects_old_token_and_accepts_replacement(self):
        calls = []

        async def state(request):
            calls.append(request.headers.get("Authorization"))
            if calls[-1] != "Bearer replacement-test-token":
                return web.json_response({"error": "credential_mismatch"}, status=403)
            return web.json_response({"apiVersion": 1, "device": {"id": "SL-TEST"}})

        app = web.Application()
        app.router.add_get("/api/v1/state", state)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        async with ClientSession() as session:
            client = API.ShevLoggerApi(session, "127.0.0.1", "old-test-token")
            # A random loopback port avoids touching any real logger in tests.
            client._base_url = f"http://127.0.0.1:{port}/api/v1"
            with self.assertRaises(API.ShevLoggerAuthError) as caught:
                await client.async_get_state()
            self.assertEqual(caught.exception.reason, "invalid_auth")
            client = API.ShevLoggerApi(session, "127.0.0.1", "replacement-test-token")
            client._base_url = f"http://127.0.0.1:{port}/api/v1"
            self.assertEqual(
                (await client.async_get_state())["device"]["id"], "SL-TEST"
            )
        self.assertEqual(
            calls, ["Bearer old-test-token", "Bearer replacement-test-token"]
        )

    async def test_known_auth_reasons_include_status_without_response_body(self):
        for status, code, reason in (
            (401, "missing_bearer", "missing_bearer"),
            (403, "credential_mismatch", "invalid_auth"),
        ):
            payload = ('{"error":"' + code + '","token":"private-secret"}').encode()
            with self.assertRaises(API.ShevLoggerAuthError) as caught:
                await API.ShevLoggerApi._raise_for_status(Response(status, payload))
            self.assertEqual(caught.exception.reason, reason)
            self.assertIn(str(status), str(caught.exception))
            self.assertNotIn("private-secret", str(caught.exception))

    async def test_unknown_or_malformed_auth_bodies_still_fail_closed(self):
        for payload in (
            b"private-secret",
            b"\xff",
            b"[]",
            b"null",
            b'{"error":"private-secret"}',
            b'{"error":["missing_bearer"]}',
            b"x" * 5000,
        ):
            for status in (401, 403):
                with self.assertRaises(API.ShevLoggerAuthError) as caught:
                    await API.ShevLoggerApi._raise_for_status(Response(status, payload))
                self.assertEqual(caught.exception.reason, "auth_rejected")
                self.assertNotIn("private-secret", str(caught.exception))

    async def test_auth_rejection_is_not_retried_or_treated_as_live_data(self):
        session = Session(403, b'{"error":"credential_mismatch"}')
        client = API.ShevLoggerApi(session, "192.168.1.101", "private-secret")
        with self.assertRaises(API.ShevLoggerAuthError):
            await client.async_get_state()
        self.assertEqual(len(session.calls), 1)

    async def test_authenticated_read_keeps_token_in_header_and_refuses_redirects(self):
        session = Session(200, b'{"apiVersion":1,"device":{"id":"SL-TEST"}}')
        client = API.ShevLoggerApi(session, "192.168.1.101", " private-secret ")
        result = await client.async_get_state()
        self.assertEqual(result["device"]["id"], "SL-TEST")
        args, kwargs = session.calls[0]
        self.assertEqual(args, ("GET", "http://192.168.1.101/api/v1/state"))
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer private-secret"})
        self.assertIs(kwargs["allow_redirects"], False)

    async def test_redirect_is_reported_as_connection_error(self):
        with self.assertRaisesRegex(API.ShevLoggerConnectionError, "redirect refused"):
            await API.ShevLoggerApi._raise_for_status(Response(302, b""))

    async def test_unsupported_success_payload_remains_connection_error(self):
        for payload in (b"[]", b"null", b'{"apiVersion":2}', b"not-json"):
            session = Session(200, payload)
            client = API.ShevLoggerApi(session, "logger.local", "private-secret")
            original_delay = API.HTTP_RETRY_DELAY_SECONDS
            API.HTTP_RETRY_DELAY_SECONDS = 0
            try:
                with self.assertRaises(API.ShevLoggerConnectionError):
                    await client.async_get_state()
            finally:
                API.HTTP_RETRY_DELAY_SECONDS = original_delay

    async def test_outages_come_from_the_gateway_and_old_firmware_is_unsupported(self):
        session = Session(200, b'{"apiVersion":1,"reason":"","days":[]}')
        client = API.ShevLoggerApi(session, "192.168.1.20", "test-token")
        self.assertEqual((await client.async_get_outages())["apiVersion"], 1)
        self.assertEqual(session.calls[0][0], ("GET", "http://192.168.1.20/api/v1/outages"))
        # Firmware without the endpoint answers 404: unsupported, not retried.
        old = Session(404, b"")
        with self.assertRaises(API.ShevLoggerUnsupportedError):
            await API.ShevLoggerApi(old, "192.168.1.20", "test-token").async_get_outages()
        self.assertEqual(len(old.calls), 1)
        cloud = Session(200, b'{"apiVersion":1,"reason":"binding_missing","days":[]}')
        await API.ShevLoggerCloudApi(cloud, "grant", "SL-TEST").async_get_outages()
        self.assertEqual(
            cloud.calls[0][0],
            ("GET", "https://smartshev.pp.ua/api/v1/devices/SL-TEST/outages"),
        )

    async def test_cloud_reads_the_gateway_contract_from_the_device_api(self):
        session = Sequence(
            (200, b'{"apiVersion":1,"metaRevision":3,"available":true,"data":{"soc":64}}'),
            (200, b'{"apiVersion":1,"metaRevision":3,"done":true,"entities":[{"key":"soc"}]}'),
        )
        client = API.ShevLoggerCloudApi(session, "grant", "SL/TEST")
        self.assertEqual((await client.async_get_state())["data"], {"soc": 64})
        schema = await client.async_get_schema()
        self.assertEqual(schema["entities"], [{"key": "soc"}])
        self.assertEqual(
            [call[0] for call in session.calls],
            [("GET", "https://smartshev.pp.ua/api/v1/devices/SL%2FTEST/state"),
             ("GET", "https://smartshev.pp.ua/api/v1/devices/SL%2FTEST/schema?cursor=0")],
        )

    def test_host_normalization_accepts_local_ipv4_and_hostname(self):
        for raw, expected in (
            ("192.168.1.101", "192.168.1.101"),
            (" http://192.168.1.101/ ", "192.168.1.101"),
            ("http://Logger.local:80/", "logger.local"),
        ):
            self.assertEqual(API.normalize_host(raw), expected)

    def test_ambiguous_or_unsupported_addresses_are_rejected(self):
        for raw in (
            "",
            "http://",
            "https://logger.local",
            "logger.local:81",
            "logger.local:bad",
            "logger.local/api",
            "logger.local?x=1",
            "logger.local#x",
            "user:private-secret@logger.local",
            "bad host",
            "[::1]",
        ):
            with self.assertRaises(ValueError, msg=raw):
                API.normalize_host(raw)


if __name__ == "__main__":
    unittest.main()
