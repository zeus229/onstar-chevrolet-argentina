"""Read-only diagnostic dump: redaction, rejected fields and HTTP failures."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

path = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('client_dump', path)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)

VIN = 'TESTVIN0000000001'


def make():
    c = client.OnStarClient('test-user', 'test-password', 'test-secret', 'test-device')
    c.health = Mock(return_value={'vin': VIN, 'diagnostics': [{'name': 'x', 'diagnosticElements': [
        {'name': 'ODO_READ', 'value': '10'}]}], 'note': 'vehicle ' + VIN, 'location': {'lat': 1.0}})
    return c


def graphql(field_values):
    def request(path, method=None, data=None):
        query = json.loads(data)['query']
        for name, value in field_values.items():
            if name + ' {' in query:
                if value is None:
                    return {'errors': [{'message': 'unknown field'}]}
                return {'data': {'vehicle': {'vehicleStatus': {'diagnostics': {name: value}}}}}
        return {'data': {'vehicle': {'vehicleStatus': {'diagnostics': {}}}}}
    return request


class DumpTests(unittest.TestCase):
    def test_redacts_identifiers_and_classifies_fields(self):
        c = make()
        c._json_request = Mock(side_effect=graphql({
            'TIRE_PRESSURE_LF': {'value': '230', 'uom': 'kPa', 'cts': '2026-12-05T00:00:00Z'},
            'TIRE_PRESSURE_RF': None}))
        with patch.object(client.time, 'sleep'):
            dump = c.dump_diagnostics(VIN)
        self.assertEqual(dump['probes']['TIRE_PRESSURE_LF']['estado'], 'CON_DATOS')
        self.assertEqual(dump['probes']['TIRE_PRESSURE_RF']['estado'], 'RECHAZADO')
        self.assertEqual(dump['probes']['ENGINE_RPM']['estado'], 'SIN_DATOS')
        text = json.dumps(dump)
        self.assertNotIn(VIN, text)
        self.assertEqual(dump['health']['vin'], '<oculto>')
        self.assertEqual(dump['health']['location'], '<oculto>')
        self.assertEqual(dump['health']['note'], 'vehicle <VIN>')
        self.assertEqual(dump['health']['diagnostics'][0]['diagnosticElements'][0]['value'], '10')

    def test_http_failure_stops_probing_without_sending_commands(self):
        c = make()
        c._json_request = Mock(side_effect=client.OnStarError('Consulta OnStar rechazada (HTTP 429)'))
        with patch.object(client.time, 'sleep') as sleep:
            dump = c.dump_diagnostics(VIN)
        self.assertTrue(dump['interrumpido'])
        self.assertEqual(c._json_request.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(len(dump['probes']), 1)

    def test_auth_failure_propagates(self):
        c = make()
        c._json_request = Mock(side_effect=client.OnStarAuthError('Rejected'))
        with self.assertRaises(client.OnStarAuthError):
            c.dump_diagnostics(VIN)

    def test_only_reads_graphql_and_never_posts_a_control(self):
        c = make()
        c._json_request = Mock(side_effect=graphql({}))
        with patch.object(client.time, 'sleep'):
            c.dump_diagnostics(VIN)
        for call in c._json_request.call_args_list:
            self.assertIn('/digitaltwin/gql/', call.args[0])
            self.assertNotIn('/veh/cmd/', call.args[0])


if __name__ == '__main__':
    unittest.main()
