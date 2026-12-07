"""Offline ledger administration. No credentials, HA import or network operations.

Stop Core and verify the vehicle before reconciliation. Never delete/reset a
ledger to unblock commands. stdout from --inspect is private (requestId).
"""
import argparse
import getpass
import importlib.util
import json
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parents[1] / 'custom_components/onstar_uy/client.py'
spec = importlib.util.spec_from_file_location('onstar_ledger_client', SOURCE)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path', required=True, type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--initialize', action='store_true')
    group.add_argument('--inspect', action='store_true')
    group.add_argument('--reconcile', action='store_true')
    args = parser.parse_args()
    try:
        if args.initialize:
            if input('Confirmación (REGISTRO NUEVO SIN ORDENES PREVIAS): ') != 'REGISTRO NUEVO SIN ORDENES PREVIAS':
                raise ValueError()
            client.EngineJournal.initialize(args.path)
            print('Registro creado. No se enviaron órdenes.')
            return 0
        vin = getpass.getpass('VIN (entrada privada local, no se imprime): ')
        journal = client.EngineJournal(args.path)
        if args.inspect:
            print(json.dumps(journal.inspect(vin)))
        else:
            attempt = input('Identificador exacto del intento pendiente: ')
            acknowledgement = input('Confirmación (VERIFIQUE PRESENCIALMENTE Y RECONCILIE LA ORDEN): ')
            journal.reconcile(vin, attempt, acknowledgement=acknowledgement)
            print('Reconciliación verificada. No se enviaron órdenes.')
        return 0
    except Exception:
        print('Operación rechazada; conservar registro y bloqueo. No se enviaron órdenes.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
