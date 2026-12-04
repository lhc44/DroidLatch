import unittest

from droidlatch.ai_prompts import certificate_for, native_for


class AiPromptTests(unittest.TestCase):
    def test_native_fills_entire_address(self):
        result = native_for("example.test", 17446)
        self.assertIn("adb connect example.test:17446", result)
        self.assertNotIn("<设备地址>", result)

    def test_certificate_uses_fixed_link_and_only_required_http_opt_in(self):
        url = "https://example.test/join?scope=" + "s" * 43
        secure = certificate_for(url)
        self.assertIn(f'--join "{url}"', secure)
        self.assertNotIn("--allow-http", secure.splitlines()[1])
        insecure = certificate_for(url.replace("https:", "http:"), public_http=True)
        self.assertEqual([line.count("--allow-http") for line in insecure.splitlines()
                          if "python -m droidlatch" in line], [1, 1, 1])
