import copy
import unittest
from unittest.mock import AsyncMock, patch

import voluptuous as vol
from support import API, FLOW, FakeHass, FlowAbort, translation


class ConfigFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = FakeHass()
        self.entry = self.hass.entry
        self.original = copy.deepcopy(self.entry.data)
        self.flow = FLOW.ShevLoggerConfigFlow()
        self.flow.hass = self.hass
        self.flow.context = {"entry_id": self.entry.entry_id}
        self.api_patch = patch.object(FLOW, "ShevLoggerApi")
        self.api = self.api_patch.start()
        self.addCleanup(self.api_patch.stop)
        self.read = AsyncMock(
            return_value={"apiVersion": 1, "device": {"id": "SL-TEST"}}
        )
        self.api.return_value.async_get_state = self.read

    def unchanged(self):
        self.assertEqual(self.entry.data, self.original)
        self.assertEqual(self.hass.updates, [])
        self.assertEqual(self.hass.reloads, [])

    async def test_connection_menu_prioritizes_account_and_keeps_offline_setup(self):
        result = await self.flow.async_step_user()
        self.assertEqual(result["menu_options"], ["account", "lan"])

    async def account_selection(self, cloud, device_id):
        client = cloud.return_value
        client.async_begin_account_link = AsyncMock(return_value={
            "code": "c" * 32, "approval": "a" * 32,
        })
        client.async_poll_account_link = AsyncMock(side_effect=[
            {"pending": True},
            {"ticket": "private-selection-ticket", "devices": [
                {"id": "SL-ONE", "name": "Home", "lan": True, "cloud": True},
                {"id": "SL-TWO", "name": "Workshop", "lan": False, "cloud": True},
            ]},
        ])
        client.async_connect_account = AsyncMock(return_value="private-device-credential")
        authorization = await self.flow.async_step_account()
        self.assertIn("/account/connect-home-assistant#", authorization["description_placeholders"]["account_url"])
        self.assertNotIn("c" * 32, str(authorization))
        pending = await self.flow.async_step_account({})
        self.assertEqual(pending["errors"]["base"], "account_link_pending")
        selection = await self.flow.async_step_account({})
        self.assertEqual(selection["step_id"], "account_device")
        self.assertNotIn("private-selection-ticket", str(selection))
        client.async_connect_account.assert_not_called()
        modes = await self.flow.async_step_account_device({"device": device_id})
        return client, modes

    async def test_account_chooses_gateway_then_only_permitted_modes(self):
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client, modes = await self.account_selection(cloud, "SL-TWO")
            self.assertEqual(modes["menu_options"], ["account_cloud"])
            result = await self.flow.async_step_account_cloud()
            client.async_connect_account.assert_awaited_once_with("SL-TWO", "cloud")
            self.assertEqual(self.flow.unique_id, "SL-TWO")
            self.assertEqual(result["data"], {"cloud_token": "private-device-credential"})

    async def test_account_lan_validates_address_and_matches_the_selected_gateway(self):
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client, modes = await self.account_selection(cloud, "SL-ONE")
            self.assertEqual(modes["menu_options"], ["account_lan", "account_cloud"])
            unsafe = await self.flow.async_step_account_lan({"host": "8.8.8.8"})
            self.assertEqual(unsafe["errors"]["host"], "invalid_local_address")
            client.async_connect_account.assert_not_called()
            different = await self.flow.async_step_account_lan()
            self.assertEqual(different["errors"]["base"], "wrong_device")
            self.assertNotIn("private-device-credential", str(different))
            self.read.return_value = {"device": {"id": "SL-ONE"}}
            result = await self.flow.async_step_account_lan({"host": "192.168.1.50"})
            client.async_connect_account.assert_awaited_once_with("SL-ONE", "lan")
            self.assertEqual(result["data"], {"host": "192.168.1.50", "token": "private-device-credential"})

    async def test_cloud_reauth_only_replaces_grant_for_same_gateway(self):
        self.entry.data = {"cloud_token": "old-grant"}
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(return_value={
                "code": "c" * 32, "approval": "a" * 32,
            })
            client.async_poll_account_link = AsyncMock(return_value={
                "ticket": "ticket",
                "devices": [{"id": "SL-TEST", "name": "Home", "cloud": True},
                            {"id": "SL-OTHER", "name": "Workshop", "cloud": True}],
            })
            client.async_connect_account = AsyncMock(return_value="new-grant")
            # The prompt may wait for hours and Home Assistant repeats the step
            # when it is opened, while a login link lives only five minutes.
            self.assertEqual((await self.flow.async_step_reauth(self.entry.data))["step_id"], "reauth_cloud")
            self.assertEqual((await self.flow.async_step_reauth_cloud())["step_id"], "reauth_cloud")
            client.async_begin_account_link.assert_not_called()
            self.assertEqual((await self.flow.async_step_reauth_cloud({}))["step_id"], "account")
            client.async_begin_account_link.assert_awaited_once_with()
            result = await self.flow.async_step_account({})
            client.async_connect_account.assert_awaited_once_with("SL-TEST", "cloud")
            self.assertEqual(result["reason"], "reauth_successful")
            self.assertEqual(self.entry.data, {"cloud_token": "new-grant"})
            self.assertEqual(self.hass.reloads, ["original-entry"])

    async def test_cloud_reauth_stays_open_while_the_server_is_unreachable(self):
        self.entry.data = {"cloud_token": "old-grant"}
        offline = API.ShevLoggerConnectionError("offline")
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(side_effect=[
                offline, {"code": "c" * 32, "approval": "a" * 32}, offline,
            ])
            client.async_poll_account_link = AsyncMock(
                side_effect=API.ShevLoggerAuthError(401, "invalid_pairing")
            )
            await self.flow.async_step_reauth(self.entry.data)
            refused = await self.flow.async_step_reauth_cloud({})
            self.assertEqual(refused.get("step_id"), "reauth_cloud")
            self.assertEqual(refused["errors"], {"base": "cloud_unreachable"})
            self.assertEqual((await self.flow.async_step_reauth_cloud({}))["step_id"], "account")
            # The link has expired and a new one cannot be created right now.
            refused = await self.flow.async_step_account({})
            self.assertEqual(refused.get("step_id"), "reauth_cloud")
            self.assertEqual(refused["errors"], {"base": "cloud_unreachable"})
        self.assertEqual(self.hass.updates, [])

    async def test_a_failed_cloud_login_keeps_the_prompt_and_names_the_reason(self):
        self.entry.data = {"cloud_token": "old-grant"}
        own = {"id": "SL-TEST", "name": "Home", "lan": True, "cloud": True}
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(return_value={
                "code": "c" * 32, "approval": "a" * 32,
            })
            client.async_connect_account = AsyncMock(side_effect=[
                API.ShevLoggerConnectionError("HTTP 502"), "new-grant",
            ])
            await self.flow.async_step_reauth(self.entry.data)
            for reply, error in (
                ({"ticket": "ticket", "devices": [{**own, "id": "SL-OTHER"}]}, "account_without_gateway"),
                ({"ticket": "ticket", "devices": []}, "account_without_gateway"),
                ({"ticket": "ticket", "devices": [{**own, "cloud": False}]}, "account_without_gateway"),
                ({"devices": [own]}, "cloud_unreachable"),
                ({"ticket": "ticket", "devices": [own]}, "cloud_unreachable"),
            ):
                with self.subTest(reply=reply):
                    client.async_poll_account_link = AsyncMock(return_value=reply)
                    await self.flow.async_step_reauth_cloud({})
                    result = await self.flow.async_step_account({})
                    self.assertEqual(result.get("step_id"), "reauth_cloud", result.get("reason"))
                    self.assertEqual(result["errors"], {"base": error})
                    self.assertIn(error, translation("uk")["config"]["error"])
            self.assertEqual(self.hass.updates, [])
            # The same prompt takes the next sign-in, each time with its own link.
            await self.flow.async_step_reauth_cloud({})
            result = await self.flow.async_step_account({})
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(self.entry.data, {"cloud_token": "new-grant"})
        self.assertEqual(client.async_begin_account_link.await_count, 6)

    async def test_a_failed_login_ends_a_window_the_owner_opened(self):
        self.entry.data = {"cloud_token": "old-grant"}
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(return_value={
                "code": "c" * 32, "approval": "a" * 32,
            })
            for open_window, devices, reason in (
                (self.flow.async_step_account, [], "no_account_gateways"),
                (self.flow.async_step_reconfigure, [
                    {"id": "SL-OTHER", "name": "Workshop", "cloud": True},
                ], "cloud_link_failed"),
            ):
                with self.subTest(reason=reason):
                    client.async_poll_account_link = AsyncMock(
                        return_value={"ticket": "ticket", "devices": devices}
                    )
                    await open_window()
                    self.assertEqual(
                        await self.flow.async_step_account({}), {"type": "abort", "reason": reason}
                    )

    async def test_changing_a_cloud_connection_opens_the_login_at_once(self):
        # Here the owner is already in front of the form.
        self.entry.data = {"cloud_token": "old-grant"}
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(return_value={
                "code": "c" * 32, "approval": "a" * 32,
            })
            client.async_poll_account_link = AsyncMock(return_value={
                "ticket": "ticket", "devices": [{"id": "SL-TEST", "name": "Home", "cloud": True}],
            })
            client.async_connect_account = AsyncMock(return_value="new-grant")
            self.assertEqual((await self.flow.async_step_reconfigure())["step_id"], "account")
            result = await self.flow.async_step_account({})
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(self.entry.data, {"cloud_token": "new-grant"})

    async def test_a_refused_login_check_keeps_the_link(self):
        with patch.object(FLOW, "ShevLoggerAccountLink") as cloud:
            client = cloud.return_value
            client.async_begin_account_link = AsyncMock(return_value={
                "code": "c" * 32, "approval": "a" * 32,
            })
            client.async_poll_account_link = AsyncMock(side_effect=API.ShevLoggerError("HTTP 403"))
            await self.flow.async_step_account()
            result = await self.flow.async_step_account({})
            self.assertEqual(result["errors"], {"base": "cloud_unreachable"})
            client.async_begin_account_link.assert_awaited_once_with()

    def token_field(self, result):
        schema = result["data_schema"].schema
        field = next(key for key in schema if key.schema == "token")
        self.assertIs(field.default, vol.UNDEFINED)
        self.assertEqual(schema[field].config["type"], "password")
        self.assertNotIn("stored-secret", str(result))
        self.assertNotIn("replacement-secret", str(result))
        return field

    async def test_reconfigure_prefills_host_but_never_token(self):
        result = await self.flow.async_step_reconfigure()
        self.assertEqual(result["step_id"], "reconfigure")
        self.assertIsInstance(self.token_field(result), vol.Optional)
        self.assertEqual(result["data_schema"]({}), {"host": "192.168.1.101"})
        self.read.assert_not_awaited()
        self.unchanged()

    async def test_ip_only_change_preserves_token_identity_and_metadata(self):
        result = await self.flow.async_step_reconfigure(
            {"host": "http://192.168.1.102/"}
        )
        self.api.assert_called_once_with(
            self.hass.session, "192.168.1.102", "stored-secret"
        )
        self.assertEqual(result, {"type": "abort", "reason": "reconfigure_successful"})
        self.assertIs(self.hass.entry, self.entry)
        self.assertEqual(self.entry.data, {**self.original, "host": "192.168.1.102"})
        self.assertEqual(self.entry.unique_id, "SL-TEST")
        self.assertEqual(self.entry.title, "My custom logger name")
        self.assertEqual(self.entry.options, {"keep": True})
        self.assertEqual(self.hass.reloads, ["original-entry"])

    async def test_whitespace_token_keeps_existing_secret(self):
        await self.flow.async_step_reconfigure({"host": "logger.local", "token": "   "})
        self.assertEqual(self.entry.data["token"], "stored-secret")

    async def test_token_only_change_uses_same_entry(self):
        await self.flow.async_step_reconfigure(
            {"host": "192.168.1.101", "token": " replacement-secret "}
        )
        self.assertEqual(
            self.entry.data, {**self.original, "token": "replacement-secret"}
        )
        self.assertEqual(self.hass.updates, ["original-entry"])

    async def test_reauth_allows_host_edit_and_requires_new_input(self):
        result = await self.flow.async_step_reauth(self.entry.data)
        self.assertEqual(result["step_id"], "reauth_confirm")
        self.assertIsInstance(self.token_field(result), vol.Required)
        with self.assertRaises(vol.Invalid):
            result["data_schema"]({})
        result = await self.flow.async_step_reauth_confirm(
            {"host": "logger.local", "token": "replacement-secret"}
        )
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(
            self.entry.data,
            {**self.original, "host": "logger.local", "token": "replacement-secret"},
        )
        self.assertEqual(self.hass.reloads, ["original-entry"])

    async def test_blank_reauth_never_reuses_the_old_token(self):
        result = await self.flow.async_step_reauth_confirm(
            {"host": "logger.local", "token": "  "}
        )
        self.assertEqual(result["errors"], {"token": "token_required"})
        self.read.assert_not_awaited()
        self.unchanged()

    async def test_successful_reauth_reloads_even_if_token_is_unchanged(self):
        result = await self.flow.async_step_reauth_confirm(
            {"host": self.entry.data["host"], "token": "stored-secret"}
        )
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(self.hass.reloads, ["original-entry"])

    async def test_wrong_logger_is_rejected_in_both_flows(self):
        self.read.return_value = {"device": {"id": "SL-OTHER"}}
        for step in (
            self.flow.async_step_reconfigure,
            self.flow.async_step_reauth_confirm,
        ):
            result = await step({"host": "other.local", "token": "replacement-secret"})
            self.assertEqual(result["errors"], {"base": "wrong_device"})
            self.token_field(result)
            self.unchanged()

    async def test_missing_or_malformed_identity_cannot_overwrite_entry(self):
        for device in (None, {}, {"id": None}, {"id": ""}, {"id": 7}, {"id": "  "}):
            self.read.return_value = {"device": device}
            result = await self.flow.async_step_reconfigure({"host": "new.local"})
            self.assertEqual(result["errors"], {"base": "cannot_connect"})
            self.unchanged()

    async def test_auth_errors_are_specific_and_do_not_leak_submitted_token(self):
        for reason in ("invalid_auth", "missing_bearer", "auth_rejected"):
            self.read.side_effect = API.ShevLoggerAuthError(403, reason)
            for step in (
                self.flow.async_step_reconfigure,
                self.flow.async_step_reauth_confirm,
            ):
                result = await step(
                    {"host": "new.local", "token": "replacement-secret"}
                )
                self.assertEqual(result["errors"], {"base": reason})
                self.token_field(result)
                self.unchanged()

    async def test_network_error_keeps_configuration_and_form_editable(self):
        self.read.side_effect = API.ShevLoggerConnectionError("offline")
        result = await self.flow.async_step_reconfigure({"host": "new.local"})
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.assertEqual(result["data_schema"]({})["host"], "new.local")
        self.unchanged()
        self.read.side_effect = None
        result = await self.flow.async_step_reconfigure({"host": "fixed.local"})
        self.assertEqual(result["reason"], "reconfigure_successful")

    async def test_bad_address_never_sends_the_token(self):
        for host in (
            "",
            "http://",
            "http://user:secret@logger.local",
            "https://logger.local",
            "logger.local:8123",
            "logger.local/api",
            "logger.local?token=secret",
        ):
            result = await self.flow.async_step_reconfigure({"host": host})
            self.assertEqual(result["errors"], {"host": "invalid_host"})
            self.unchanged()
        self.api.assert_not_called()

    async def test_entry_removed_during_validation_cannot_be_recreated(self):
        async def remove_entry():
            self.hass.entry = None
            return {"device": {"id": "SL-TEST"}}

        self.read.side_effect = remove_entry
        result = await self.flow.async_step_reconfigure({"host": "new.local"})
        self.assertEqual(result["reason"], "entry_changed")
        self.unchanged()

    async def test_concurrent_change_is_not_overwritten(self):
        async def change_entry():
            self.entry.data = {**self.original, "host": "changed.local"}
            return {"device": {"id": "SL-TEST"}}

        self.read.side_effect = change_entry
        result = await self.flow.async_step_reconfigure({"host": "new.local"})
        self.assertEqual(result["reason"], "entry_changed")
        self.assertEqual(self.entry.data["host"], "changed.local")
        self.assertEqual(self.hass.updates, [])

    async def test_missing_entry_or_identity_aborts_without_network(self):
        self.entry.unique_id = None
        result = await self.flow.async_step_reconfigure()
        self.assertEqual(result["reason"], "missing_identity")
        self.hass.entry = None
        result = await self.flow.async_step_reconfigure()
        self.assertEqual(result["reason"], "entry_not_found")
        self.api.assert_not_called()

    async def test_initial_setup_still_creates_entry_with_valid_identity(self):
        self.hass.entry = None
        result = await self.flow.async_step_lan(
            {"host": "logger.local", "token": " new-secret "}
        )
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(
            result["data"], {"host": "logger.local", "token": "new-secret"}
        )
        self.assertEqual(self.flow.unique_id, "SL-TEST")

    async def test_existing_logger_cannot_be_duplicated_by_manual_setup(self):
        with self.assertRaises(FlowAbort) as error:
            await self.flow.async_step_lan(
                {"host": "logger.local", "token": "stored-secret"}
            )
        self.assertEqual(error.exception.reason, "already_configured")
        self.unchanged()

    async def test_all_initial_forms_mask_token(self):
        self.token_field(await self.flow.async_step_lan())
        self.token_field(await self.flow.async_step_confirm())


if __name__ == "__main__":
    unittest.main()
