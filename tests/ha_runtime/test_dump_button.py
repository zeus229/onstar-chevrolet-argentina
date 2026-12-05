"""HA's entity registry rejects a string entity_category ("must be a valid EntityCategory
instance"), which silently dropped the dump button at startup."""
import unittest
from unittest.mock import Mock
from homeassistant.const import EntityCategory
from custom_components.onstar_uy.button import OnStarDumpButton


class DumpButtonRuntimeTests(unittest.TestCase):
    def test_category_is_a_real_enum_and_disabled_by_default(self):
        button = OnStarDumpButton({'client': Mock(), 'entry': Mock(), 'vin': 'FAKE-A'})
        self.assertIsInstance(button.entity_category, EntityCategory)
        self.assertEqual(button.entity_category, EntityCategory.DIAGNOSTIC)
        self.assertFalse(button.entity_registry_enabled_default)


if __name__ == '__main__':
    unittest.main()
