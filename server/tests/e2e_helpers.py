"""Request gates for the board proxy and the two-org HTTPS fixtures."""

import io
import threading


class RequestGate:
  def __init__(self):
    self.seen = threading.Event()
    self.release = threading.Event()
    self.mode = None


def hold(case, source, match, *, timeout=20):
  """Hold a response until gate.release.set(), with automatic release on test cleanup.

  For QAState, pass a path to hold its next GET. For a partner HTTPS fixture, pass a
  (method, path) predicate before opening Chrome (keep-alive retains the handler).
  Arm the latter with mode 'after' to pause a computed reply or 'drop' to fail a
  write without applying it. None passes through. Only cross-origin browser traffic
  is gated, so direct fixture clients can continue updating the remote org.
  """
  gate = RequestGate()
  if isinstance(match, str):
    gate.release = source.hold_next(match, method='GET', timeout=timeout, seen=gate.seen)
  else:
    server = source['httpd']
    base = server.RequestHandlerClass

    class Held(base):
      def _dispatch(self, method):
        mode = gate.mode
        origin = self.headers.get('Origin')
        if mode not in ('after', 'drop') or not origin or origin == source['base'] or method == 'OPTIONS' or not match(method, self.path):
          return super()._dispatch(method)
        if mode == 'after':
          real, self.wfile = self.wfile, io.BytesIO()
          try:
            super()._dispatch(method)
          finally:
            buf, self.wfile = self.wfile, real
        gate.seen.set()
        gate.release.wait(timeout)
        if mode == 'drop':
          return self._send_hook_json(503, {'error': 'held_request_dropped'})
        real.write(buf.getvalue())
        real.flush()

    server.RequestHandlerClass = Held
    case.addCleanup(setattr, server, 'RequestHandlerClass', base)
  case.addCleanup(gate.release.set)
  return gate
