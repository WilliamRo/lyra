#!/usr/bin/env python3
"""Refresh the offline ISO 4217 currency list from SIX List One. Run manually and review the diff."""
import argparse
import json
from pathlib import Path
import re
from urllib.request import urlopen
import xml.etree.ElementTree as ET

SOURCE = 'https://www.six-group.com/dam/download/financial-information/data-center/iso-currrency/lists/list-one.xml'
OUTPUT = Path(__file__).resolve().parents[1] / 'server' / 'lyra_server' / 'currencies.json'


def catalog(xml):
  root = ET.fromstring(xml)
  codes = {}
  for entry in root.findall('CcyTbl/CcyNtry'):
    code = entry.findtext('Ccy')
    name = entry.find('CcyNm')
    units = entry.findtext('CcyMnrUnts', '')
    if not code or not units.isdigit() or name.get('IsFund') == 'true':
      continue
    if not re.fullmatch('[A-Z]{3}', code) or int(units) > 9:
      raise ValueError('invalid ISO currency record')
    if code in codes and codes[code]['minor_units'] != int(units):
      raise ValueError('inconsistent minor units for ' + code)
    codes[code] = {'name': name.text.strip(), 'minor_units': int(units)}
  if len(codes) < 140 or not {'USD', 'CNY', 'JPY', 'KWD'} <= codes.keys():
    raise ValueError('incomplete List One')
  return {'as_of': root.attrib['Pblshd'], 'source': SOURCE, 'currencies': dict(sorted(codes.items()))}


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--xml', type=Path, help='local copy of SIX List One')
  args = parser.parse_args()
  with (args.xml.open('rb') if args.xml else urlopen(SOURCE, timeout=30)) as stream:
    data = catalog(stream.read())
  # Retain withdrawn codes for display of settled rows, never for new currency selections.
  if OUTPUT.exists():
    prior = json.loads(OUTPUT.read_text(encoding='utf-8'))
    history = {**prior.get('historic', {}), **prior['currencies']}
    if history.keys() - data['currencies'].keys():
      data['historic'] = {k: history[k] for k in sorted(history.keys() - data['currencies'].keys())}
  with OUTPUT.open('w', encoding='utf-8', newline='\n') as out:
    json.dump(data, out, ensure_ascii=False, indent=2)
    out.write('\n')
  print(data['as_of'], len(data['currencies']), 'currencies')
