"""MCP clients cache tool schemas by server version, so the version must move whenever a tool changes."""
import hashlib
import json
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lyra_server  # noqa: E402
from lyra_server.guest_mcp import TOOLS as GUEST_MCP_TOOLS  # noqa: E402
from lyra_server.mcp_tools import MCP_TOOLS  # noqa: E402

# Newest last. Never edit an entry that has shipped: after a tool change, raise the version and add a line.
SCHEMAS = (
  ('1.1.0', '1f742e4696cc3f63d9d470c09fe6b133e76eb00d1395ffa53c3dd120823b33d1'),
  ('1.2.0', 'ccac0c96da6fc4a8a0d224e32561b598bb5493bb3b87b07ad985f72274f69bcc'),
  ('1.2.1', 'bd6333948a8bb988c3084aa376b14fc063320e21a98bc615b446257acf62295c'),
  ('1.2.2', 'd4db4801286f118447889787e6e0642c98cfb8130083fc21a9a3404eda94fc76'),
  ('1.2.3', 'a9a231a86a1b5a74ac9ffb078e79248d90f4460a3c6a60f1ece776ca754afcf4'),
  ('1.2.4', '37e190446cd4432108227ded649d81066cfa26b935531450b6c03ff88a62586c'),
  ('1.2.5', '6247cdd7cfd3c118d33e2b6b959b0d9407984071ad4857ab4631e58d00eda9d7'),
  ('1.2.6', '02006d3fb323283885f103ffec45e1908aab61803c47c08c5d11ca41ad0ad268'),
  ('1.2.7', '0b1df4462be7c4f703fa9289c206fb2a650d46248b03f01473c12371e77b7cac'),
  ('1.2.8', '53b45de3e3d9c0df1fe8b3994e7e6faa8d5c8c7a9098c936e6808b8d0b0617d9'),
  ('1.2.9', '8440b1612be86133acbe4029b743e9ae2332574a07ec5df9edd057bdfccb8881'),
  ('1.2.10', '9e010988acac83b2e9a9f7a6c98f272cf7c1e1b040ec431cc370f926284e7a7f'),
  ('1.2.11', 'b2f48d821536fe7ee7921ed2117fa0d51fbc3f5fe3b2a46ea3c8b8b01d9ae68d'),
  ('1.2.12', '0bd11e131e6eb21464b83f899434b57f619b226c552889b7198d8b0ea1d0ae38'),
  ('1.2.13', 'c676c3c53981c024ab453a00229b10abe2aafc5e4461da6f306eeb77b4aebd37'),
  ('1.2.14', 'e441dca618d25bfaf7d0d3b1c17d99140e88bed58162f2205ad527dedbaa8b91'),
  ('1.2.15', 'e83defe7296be7f2011bcf697c9bb930a50a7af394caf10d342067db4691a729'),
  ('1.2.16', '854626adf7ab1b3ab65e9f4dcd8a1b0f78e56f0dfbdcf1d0f2df003f5b88cc38'),
  ('1.2.17', '9308d23ff45180f5654f1062b2418a41fe283c6f47f0928582473116cf1d319b'),
  ('1.2.18', '78d6baeb4f9ba934176e41d44cca640f58953109f2add51ff8c2e3fc94407b3f'),
)


def schema_digest(*catalogs):
  """SHA-256 of every tool, in order, independent of dict key order."""
  return hashlib.sha256(json.dumps(catalogs, sort_keys=True, ensure_ascii=False,
                                   separators=(',', ':')).encode('utf-8')).hexdigest()


def _numbers(version):
  return tuple(int(n) for n in version.split('.'))


class McpVersionGuardTests(unittest.TestCase):
  def test_the_version_moves_with_the_tool_schemas(self):
    version, digest = SCHEMAS[-1]
    now = schema_digest(MCP_TOOLS, GUEST_MCP_TOOLS)
    self.assertEqual(
      (lyra_server.__version__, now), (version, digest),
      'The MCP tools or the version changed. Raise __version__ in server/lyra_server/__init__.py and the version in '
      f"server/pyproject.toml, then add ('<new version>', '{now}') to SCHEMAS in this file.")

  def test_history_only_grows(self):
    versions = [_numbers(v) for v, _ in SCHEMAS]
    self.assertEqual(versions, sorted(set(versions)))

  def test_pyproject_has_the_same_version(self):
    text = (Path(lyra_server.__file__).resolve().parents[1] / 'pyproject.toml').read_text('utf-8')
    project = text.split('[project]', 1)[1].split('\n[', 1)[0]
    self.assertEqual(re.findall(r'(?m)^version\s*=\s*"([^"]+)"', project), [lyra_server.__version__])

  def test_the_digest_sees_every_kind_of_change(self):
    base = json.loads(json.dumps(MCP_TOOLS))
    same = [dict(reversed(list(t.items()))) for t in base]
    self.assertEqual(schema_digest(base), schema_digest(same), 'key order is not a change')
    edits = (lambda t: t[0].update(description='x'), lambda t: t.pop(), lambda t: t[-1].update(name='x'),
             lambda t: next(x for x in t if x['name'] == 'ask_owner')['inputSchema']['required'].append('evidence'))
    for edit in edits:
      changed = json.loads(json.dumps(MCP_TOOLS))
      edit(changed)
      self.assertNotEqual(schema_digest(base), schema_digest(changed))
      self.assertNotEqual(schema_digest(MCP_TOOLS, GUEST_MCP_TOOLS), schema_digest(changed, GUEST_MCP_TOOLS))
      self.assertNotEqual(schema_digest(MCP_TOOLS, GUEST_MCP_TOOLS), schema_digest(MCP_TOOLS, changed))


if __name__ == '__main__':
  unittest.main()
