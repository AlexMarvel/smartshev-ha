import json
import unittest
from types import SimpleNamespace

from aiohttp import (
    ClientConnectorError, ClientSession, ConnectionTimeoutError, ServerDisconnectedError, web,
)
from support import API, Response


class Session:
    def __init__(self, status, payload):
        self.response = Response(status, payload)
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class Sequence:
    """Answers each request with the next scripted (status, payload) or network error."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(*answer)

    def methods(self):
        return [args[0] for args, _ in self.calls]


class CatalogueTests(unittest.IsolatedAsyncioTestCase):
    """The gateway pages its catalogue and shortens the pages when memory is low."""

    async def read(self, answer):
        cursors = []

        def request(method, url, **kwargs):
            cursors.append(int(url.rsplit("cursor=", 1)[1]))
            page = {"apiVersion": 1, "metaRevision": 3, **answer(cursors[-1])}
            return Response(200, json.dumps(page).encode())

        session = Session(200, b"")
        session.request = request
        schema = await API.ShevLoggerApi(session, "192.168.1.20", "token").async_get_schema()
        return [entity["key"] for entity in schema["entities"]], cursors

    async def test_a_large_profile_is_complete_even_in_the_shortest_pages(self):
        def answer(cursor, total=400, page=8):
            end = min(cursor + page, total)
            return {
                "entities": [{"key": f"sensor_{index}"} for index in range(cursor, end)],
                "cursor": cursor, "nextCursor": end, "done": end >= total, "total": total,
            }

        keys, cursors = await self.read(answer)
        self.assertEqual(keys, [f"sensor_{index}" for index in range(400)])
        self.assertEqual(cursors, list(range(0, 400, 8)))

    async def test_a_broken_page_ends_the_attempt_instead_of_reading_forever(self):
        for page in (
            {"nextCursor": 0, "total": 400},
            {"nextCursor": None, "total": 400},
            {"nextCursor": 401, "total": 400},
            {"nextCursor": 8, "total": None},
            {"nextCursor": 8},
        ):
            with self.subTest(page=page):
                reads = []

                def answer(cursor):
                    reads.append(cursor)
                    self.assertLess(len(reads), 20, "the catalogue is read forever")
                    return {"entities": [], "done": False, **page}

                with self.assertRaisesRegex(API.ShevLoggerConnectionError, "Invalid entity cursor"):
                    await self.read(answer)
                self.assertEqual(reads, [0])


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

        viewer = Sequence((403, b'{"error":"device control permission required",'
                                b'"code":"device_control_required"}'))
        with self.assertRaisesRegex(API.ShevLoggerError, "control permission required") as raised:
            await API.ShevLoggerCloudApi(viewer, "grant", "SL-TEST").async_write("soc", 56)
        self.assertNotIsInstance(raised.exception, API.ShevLoggerAuthError)
        self.assertEqual(len(viewer.calls), 1)

    receipt = (202, b'{"apiVersion":1,"ok":true,"commandId":9}')

    async def test_a_lost_receipt_leaves_the_setting_unconfirmed(self):
        # The server may have queued the setting before the link broke.
        for lost in (TimeoutError(), ServerDisconnectedError()):
            with self.subTest(lost=lost):
                session = Sequence(lost)
                with self.assertRaises(API.ShevLoggerNoAnswerError):
                    await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_write("soc", 56)
                self.assertEqual(session.methods(), ["POST"])

    async def test_a_failed_status_request_is_not_an_answer_about_the_setting(self):
        session = Sequence(
            self.receipt, TimeoutError(), (502, b""), ServerDisconnectedError(),
            (404, b'{"error":"command not found"}'),
            (200, b'{"apiVersion":1,"status":"delivered"}'), TimeoutError(),
            (200, b'{"apiVersion":1,"status":"completed"}'),
        )
        result = await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(result, {"ok": True, "commandId": 9})
        self.assertEqual(session.methods(), ["POST"] + ["GET"] * 7)

    async def test_the_wait_without_any_status_ends_at_the_deadline(self):
        wait = API.CLOUD_WRITE_CONFIRM_SECONDS
        API.CLOUD_WRITE_CONFIRM_SECONDS = 0.05
        self.addCleanup(setattr, API, "CLOUD_WRITE_CONFIRM_SECONDS", wait)
        session = Sequence(self.receipt)
        reply = session.request
        session.request = lambda *args, **kwargs: (
            reply(*args, **kwargs) if args[0] == "POST" else Response(502, b"")
        )
        with self.assertRaises(API.ShevLoggerNoAnswerError):
            await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_write("soc", 56)
        self.assertEqual(session.methods(), ["POST"])

    async def test_a_refused_key_ends_the_wait_at_once(self):
        for refusal, text in (
            ((401, b'{"error":"invalid_cloud_grant"}'), "needs to be linked again"),
            ((403, b'{"error":"device_access_denied"}'), "no longer has SmartShev cloud access"),
        ):
            with self.subTest(refusal=refusal):
                session = Sequence(self.receipt, refusal)
                with self.assertRaisesRegex(API.ShevLoggerError, text):
                    await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_write("soc", 56)
                self.assertEqual(session.methods(), ["POST", "GET"])


class CloudAccessTests(unittest.IsolatedAsyncioTestCase):
    """The server answers 401 for a bad key and 403 for a good key without access."""

    async def refusal(self, status, body):
        session = Sequence((status, body), (status, body))
        with self.assertRaises(API.ShevLoggerError) as raised:
            await API.ShevLoggerCloudApi(session, "grant", "SL-TEST").async_get_state()
        self.assertEqual(len(session.calls), 1)
        return raised.exception

    async def test_a_revoked_key_needs_a_new_login(self):
        error = await self.refusal(401, b'{"error":"invalid_cloud_grant"}')
        self.assertIsInstance(error, API.ShevLoggerAuthError)
        self.assertEqual(error.reason, "invalid_cloud_grant")

    async def test_ended_access_is_no_reason_to_replace_a_valid_key(self):
        # Full ended, remote access is off or the share was removed: the same
        # key works again as soon as the access returns.
        error = await self.refusal(403, b'{"error":"device_access_denied"}')
        self.assertNotIsInstance(error, API.ShevLoggerAuthError)
        self.assertEqual(str(error), "This gateway no longer has SmartShev cloud access")

    async def test_an_unexplained_refusal_shows_only_its_status(self):
        for body in (b"<html>private-secret</html>", b"\xff", b"[]", b"x" * 5000):
            with self.subTest(body=body[:20]):
                error = await self.refusal(403, body)
                self.assertNotIsInstance(error, API.ShevLoggerAuthError)
                self.assertEqual(str(error), "HTTP 403")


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

    async def refused(self, status, body):
        session = Sequence((status, body))
        with self.assertRaises(API.ShevLoggerConnectionError) as raised:
            await API.ShevLoggerApi(session, "192.168.1.20", "token").async_write("soc", 56)
        self.assertEqual(len(session.calls), 1)
        return str(raised.exception)

    async def test_a_refused_setting_carries_the_reason_of_the_gateway(self):
        for status, body, reason in (
            (400, b'{"error":"out of range"}', "out of range"),
            (400, b'{"ok":false,"key":"soc","raw":0,"value":56,'
                  b'"error":"inverter setting readback did not confirm value"}',
             "inverter setting readback did not confirm value"),
            (503, b'{"error":"write_queue_timeout"}', "write_queue_timeout"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(await self.refused(status, body), reason)
        self.assertEqual(await self.refused(400, b'{"error":"' + b"x" * 900 + b'"}'), "x" * 200)

    async def test_a_refusal_without_a_reason_shows_only_its_status(self):
        for body in (
            b"", b"<html>private-secret</html>", b"\xff", b"[]", b'{"error":""}',
            b'{"error":["private-secret"]}', b'{"error":"' + b"x" * 5000 + b'"}',
        ):
            with self.subTest(body=body[:30]):
                self.assertEqual(await self.refused(400, body), "HTTP 400")

    async def test_a_lost_answer_leaves_the_setting_unconfirmed(self):
        # The gateway took the request, so the inverter may hold the new value.
        for lost in (TimeoutError(), ServerDisconnectedError(), (200, b'{"ok":')):
            with self.subTest(lost=lost):
                session = Sequence(lost)
                with self.assertRaises(API.ShevLoggerNoAnswerError):
                    await API.ShevLoggerApi(session, "192.168.1.20", "token").async_write("soc", 56)
                self.assertEqual(session.methods(), ["POST"])

    async def test_a_gateway_out_of_reach_got_no_setting(self):
        target = SimpleNamespace(host="192.168.1.20", port=80, ssl=True)
        for error, text in (
            (ClientConnectorError(target, OSError(113, "No route to host")), "Cannot connect to host"),
            (ConnectionTimeoutError("Connection timeout to host 192.168.1.20"), "Connection timeout"),
        ):
            with self.subTest(error=error):
                session = Sequence(error)
                with self.assertRaisesRegex(API.ShevLoggerConnectionError, text) as raised:
                    await API.ShevLoggerApi(session, "192.168.1.20", "token").async_write("soc", 56)
                self.assertNotIsInstance(raised.exception, API.ShevLoggerNoAnswerError)
                self.assertEqual(session.methods(), ["POST"])

    async def test_a_silent_gateway_is_explained_in_the_log(self):
        delay = API.HTTP_RETRY_DELAY_SECONDS
        API.HTTP_RETRY_DELAY_SECONDS = 0
        self.addCleanup(setattr, API, "HTTP_RETRY_DELAY_SECONDS", delay)
        session = Sequence(TimeoutError(), TimeoutError())
        with self.assertRaises(API.ShevLoggerConnectionError) as raised:
            await API.ShevLoggerApi(session, "192.168.1.20", "token").async_get_state()
        self.assertEqual(str(raised.exception), "No answer in time")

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
            # The gateway's word for a wrong key since October 2026.
            (403, "access_denied", "invalid_auth"),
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
