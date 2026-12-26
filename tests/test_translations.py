"""Every text the integration shows exists in both languages."""

import re
import unittest

from support import translation


def texts(value, prefix=""):
    return {
        name: text
        for key, child in value.items()
        for name, text in (
            texts(child, prefix + key + ".").items()
            if isinstance(child, dict)
            else [(prefix + key, child)]
        )
    }


class TranslationTests(unittest.TestCase):
    def test_both_languages_have_the_same_texts_and_placeholders(self):
        english, ukrainian = texts(translation("en")), texts(translation("uk"))
        self.assertEqual(set(english), set(ukrainian))
        for name, text in english.items():
            with self.subTest(name=name):
                self.assertTrue(text.strip() and ukrainian[name].strip())
                self.assertEqual(*(
                    set(re.findall(r"{(\w+)}", item)) for item in (text, ukrainian[name])
                ))

    def test_every_locale_covers_editing_and_recovery(self):
        for language in ("en", "uk"):
            translated = translation(language)
            for step in ("reconfigure", "reauth_confirm"):
                self.assertEqual(
                    set(translated["config"]["step"][step]["data"]), {"host", "token"}
                )
            self.assertIn("description", translated["config"]["step"]["reauth_cloud"])
            for reason in ("invalid_auth", "missing_bearer", "auth_rejected", "wrong_device"):
                self.assertIn(reason, translated["config"]["error"])

    def test_the_gateway_firmware_version_is_named_in_both_languages(self):
        for language, name in (
            ("en", "Gateway firmware version"), ("uk", "Версія прошивки шлюзу"),
        ):
            self.assertEqual(
                translation(language)["entity"]["sensor"].get("gateway_firmware"), {"name": name}
            )


if __name__ == "__main__":
    unittest.main()
