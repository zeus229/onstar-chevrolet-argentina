"""The dump button must be a valid entity for real Home Assistant (category type, registry)."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from custom_components.onstar_uy.button import OnStarDumpButton


class DumpButtonRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_category_is_real_enum_and_registers(self):
        state = {'client': Mock(), 'entry': Mock(), 'vin': 'FAKE-A'}
        button = OnStarDumpButton(state)
        self.assertIsInstance(button.entity_category, EntityCategory)
        self.assertFalse(button.entity_registry_enabled_default)
        with tempfile.TemporaryDirectory() as directory:
            hass = HomeAssistant(directory)
            registry = er.EntityRegistry(hass)
            await registry.async_load()
            entry = registry.async_get_or_create(
                'button', 'onstar_uy', button.unique_id,
                entity_category=button.entity_category,
                disabled_by=er.RegistryEntryDisabler.INTEGRATION)
            self.assertEqual(entry.entity_category, EntityCategory.DIAGNOSTIC)


if __name__ == '__main__':
    unittest.main()
