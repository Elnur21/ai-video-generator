import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import registry
from studio.common import az_number, comparable, error_rate, normalize_az, slugify, write_json


class AzerbaijaniTextTests(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(az_number(1500), "min beş yüz")
        self.assertEqual(az_number(2026), "iki min iyirmi altı")
        self.assertEqual(az_number(1_000_000), "bir milyon")

    def test_suffixed_numbers_read_as_one_word(self):
        self.assertEqual(normalize_az("2026-cı il"), "iki min iyirmi altıncı il")
        self.assertEqual(normalize_az("9-cu, 1-ci, saat 5-də"), "doqquzuncu, birinci, saat beşdə")

    def test_dotted_and_dotless_i(self):
        self.assertEqual(normalize_az("İNSAN IŞIQ"), "insan ışıq")

    def test_error_rate_ignores_case_and_punctuation(self):
        self.assertEqual(error_rate("Salam, dünya!", "salam dünya"), 0)
        self.assertGreater(error_rate("salam dünya", "salam"), 0.3)
        self.assertEqual(comparable("15%"), "on beş faiz")

    def test_slug_keeps_azerbaijani_letters_readable(self):
        self.assertEqual(slugify("Şəki səsi"), "seki-sesi")


class RegistryTests(unittest.TestCase):
    def test_versions_count_up_and_are_never_reused(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(registry, "MODELS", Path(temp)):
            for expected in ("v001", "v002"):
                candidate = Path(temp) / "candidate"
                candidate.mkdir()
                write_json(candidate / "weights.json", {})
                self.assertEqual(registry.publish("audios", "me", candidate, {}), expected)
            self.assertEqual(registry.latest_dir("audios", "me").name, "v002")
            registry.delete_version("audios", "me", "v001")
            self.assertEqual([m["versions"][0]["version"] for m in registry.list_models("audios")], ["v002"])
            with self.assertRaises(ValueError):
                registry.version_dir("audios", "me", "../v002")


if __name__ == "__main__":
    unittest.main()
