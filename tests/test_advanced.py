"""Advanced diagnostics summary and last oil change (shapes from a real healthstatus dump)."""
import importlib.util
from datetime import date
from pathlib import Path
import types
import unittest

from test_sensors import load_platform

path = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('client_adv', path)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


def health(color='GREEN', status='NO_ACTION_REQUIRED', sub_status='NO ACTION REQUIRED', dtc=None):
    return {'advDiagnostics': {
        'advDiagnosticsStatus': status, 'advDiagnosticsStatusColor': color,
        'recommendedAction': '', 'cts': '2026-12-05T22:07:24.63Z',
        'diagnosticSystems': [
            {'systemLabel': 'ENGINE_AND_TRANSMISSION_SYSTEM', 'systemStatus': status,
             'subSystems': [{'subSystemLabel': 'IGNITION_SUBSYSTEM', 'subSystemStatus': sub_status,
                             'dtcList': dtc or []}]},
            {'systemLabel': 'AIRBAG_SYSTEM', 'systemStatus': 'NO_ACTION_REQUIRED',
             'subSystems': [{'subSystemLabel': 'COLLISION_SENSOR_SUBSYSTEM',
                             'subSystemStatus': 'NO ACTION REQUIRED', 'dtcList': []}]}]}}


class AdvancedTests(unittest.TestCase):
    def test_healthy_vehicle(self):
        result = client.advanced_status(health())
        self.assertEqual(result['estado'], 'Sin acción requerida')
        self.assertFalse(result['has_problem'])
        self.assertEqual(result['problems'], [])
        self.assertEqual(result['systems']['AIRBAG_SYSTEM'], 'NO_ACTION_REQUIRED')

    def test_trouble_code_is_a_problem(self):
        result = client.advanced_status(health(color='YELLOW', status='ACTION_REQUIRED',
                                               sub_status='ACTION REQUIRED', dtc=['P0300']))
        self.assertTrue(result['has_problem'])
        self.assertEqual(result['problems'][0]['subsistema'], 'IGNITION_SUBSYSTEM')
        self.assertEqual(result['problems'][0]['codigos'], ['P0300'])

    def test_dtc_dict_and_green_with_code_still_flagged(self):
        result = client.advanced_status(health(dtc=[{'dtcCode': 'C0035'}]))
        self.assertTrue(result['has_problem'])
        self.assertEqual(result['problems'][0]['codigos'], ['C0035'])

    def test_missing_section_is_unknown_not_healthy(self):
        for value in ({}, {'advDiagnostics': None}, {'advDiagnostics': {}}, None):
            self.assertIsNone(client.advanced_status(value))

    def test_entities_expose_unknown_when_absent_and_values_when_present(self):
        sensor = load_platform('sensor')
        binary = load_platform('binary_sensor')
        for advanced, expected_state, expected_problem in (
                (client.advanced_status(health()), 'Sin acción requerida', False),
                (client.advanced_status(health(dtc=['P0300'])), 'Sin acción requerida', True),
                (None, None, None)):
            state = {'vin': 'test-vin', 'vehicle': {}, 'coordinator': types.SimpleNamespace(
                data={'readings': {}, 'advanced': advanced})}
            self.assertEqual(sensor.OnStarAdvancedDiagnostics(state).native_value, expected_state)
            self.assertEqual(binary.AdvancedDiagnosticProblem(state).is_on, expected_problem)

    def test_oil_change_date(self):
        sensor = load_platform('sensor')
        for value, expected in (('2026-06-03', date(2026, 6, 3)), (None, None), ('basura', None)):
            state = {'vin': 'test-vin', 'vehicle': {'model': 'm'}, 'coordinator': types.SimpleNamespace(
                data={'readings': {'LAST_OIL_CHANGE_DATE': {'value': value}} if value else {}})}
            self.assertEqual(sensor.OnStarOilChangeDate(state).native_value, expected)


if __name__ == '__main__':
    unittest.main()


class TireTests(unittest.TestCase):
    def state(self, readings):
        return {'vin': 'test-vin', 'vehicle': {'model': 'm'},
                'coordinator': types.SimpleNamespace(data={'readings': readings})}

    def test_tire_pressure_values_unit_and_status(self):
        sensor = load_platform('sensor')
        readings = {
            'LEFT_FRONT_TIRE_PRESSURE': {'value': '240.0', 'unit': 'kPa', 'updated_at': '2026-12-05T22:07:24Z'},
            'LEFT_FRONT_TIRE_PRESSURE_STATUS': {'value': 'TPM_STATUS_NOMINAL', 'unit': 'N/A'}}
        tire = sensor.OnStarTireSensor(self.state(readings), *sensor.TIRE_SENSORS[0])
        self.assertEqual(tire.native_value, 240.0)
        self.assertEqual(tire.extra_state_attributes['estado_tpms'], 'TPM_STATUS_NOMINAL')
        self.assertEqual(tire.extra_state_attributes['actualizado_por_vehiculo'], '2026-12-05T22:07:24Z')

    def test_missing_wrong_unit_or_garbage_is_unknown(self):
        sensor = load_platform('sensor')
        for readings in ({}, {'LEFT_FRONT_TIRE_PRESSURE': {'value': '35', 'unit': 'PSI'}},
                         {'LEFT_FRONT_TIRE_PRESSURE': {'value': 'N/A', 'unit': 'kPa'}}):
            tire = sensor.OnStarTireSensor(self.state(readings), *sensor.TIRE_SENSORS[0])
            self.assertIsNone(tire.native_value)
            self.assertIsNone(tire.extra_state_attributes['estado_tpms'])

    def test_four_distinct_tires(self):
        sensor = load_platform('sensor')
        self.assertEqual(len({description[0] for description in sensor.TIRE_SENSORS}), 4)


class SystemProblemTests(unittest.TestCase):
    LABELS = ('ENGINE_AND_TRANSMISSION_SYSTEM', 'ANTILOCK_BRAKING_SYSTEM',
              'STABILITRAK_STABILITY_CONTROL_SYSTEM', 'AIRBAG_SYSTEM', 'EMISSIONS_SYSTEM', 'ONSTAR_SYSTEM')

    def entities(self, advanced):
        binary = load_platform('binary_sensor')
        state = {'vin': 'test-vin', 'vehicle': {}, 'coordinator': types.SimpleNamespace(
            data={'readings': {}, 'advanced': advanced})}
        return [binary.SystemProblem(state, *system) for system in binary.SYSTEMS], binary

    def test_six_systems_with_unique_ids(self):
        entities, binary = self.entities(None)
        self.assertEqual([system[0] for system in binary.SYSTEMS], list(self.LABELS))
        self.assertEqual(len({entity._attr_unique_id for entity in entities}), 6)

    def test_unknown_when_vehicle_omits_diagnostics_or_the_system(self):
        for advanced in (None, client.advanced_status(health())):
            entities, _ = self.entities(advanced)
            missing = [entity for entity in entities if entity.label not in (advanced or {}).get('systems_detail', {})]
            for entity in missing:
                self.assertIsNone(entity.is_on)
                self.assertEqual(entity.extra_state_attributes, {})

    def test_only_the_affected_system_turns_on(self):
        entities, _ = self.entities(client.advanced_status(health(dtc=['P0300'])))
        states = {entity.label: entity.is_on for entity in entities}
        self.assertTrue(states['ENGINE_AND_TRANSMISSION_SYSTEM'])
        self.assertFalse(states['AIRBAG_SYSTEM'])
        engine = next(entity for entity in entities if entity.label == 'ENGINE_AND_TRANSMISSION_SYSTEM')
        self.assertEqual(engine.extra_state_attributes['subsistemas'][0]['codigos'], ['P0300'])

    def test_non_green_system_without_codes_is_a_problem(self):
        advanced = health()
        advanced['advDiagnostics']['diagnosticSystems'][1]['systemStatusColor'] = 'YELLOW'
        result = client.advanced_status(advanced)
        self.assertTrue(result['systems_detail']['AIRBAG_SYSTEM']['has_problem'])
        self.assertFalse(result['systems_detail']['ENGINE_AND_TRANSMISSION_SYSTEM']['has_problem'])
