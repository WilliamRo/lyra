"""Loopback servers for browser tests. Keep the successful bind until the test closes it."""

import logging
import ssl
import sys
from http.server import ThreadingHTTPServer


# Chromium net/base/port_util.cc, kRestrictedPorts. The OS can assign a blocked port even
# when asked for port 0 (especially with a wider ephemeral range on a CI host).
RESTRICTED_PORTS = frozenset({
  0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
  101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179,
  389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601,
  636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
  6665, 6666, 6667, 6668, 6669, 6697, 10080,
})


def bind_for_chrome(factory, *args):
  """Retry only restricted ports. The factory returns an already bound, unstarted server."""
  for _ in range(16):
    server = factory(*args)
    if server.server_address[1] not in RESTRICTED_PORTS:
      return server
    server.server_close()
  raise RuntimeError('could not bind a Chromium-safe port after 16 attempts')


CLIENT_DISCONNECTS = (ssl.SSLEOFError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


def quiet_tls_disconnects(case):
  """web.Handler can log a TLS EOF inside dispatch, before server.handle_error runs."""
  def keep(record):
    return not (record.exc_info and isinstance(record.exc_info[1], CLIENT_DISCONNECTS))

  logger = logging.getLogger('lyra.web')
  logger.addFilter(keep)
  case.addCleanup(logger.removeFilter, keep)


class BrowserHTTPServer(ThreadingHTTPServer):
  request_queue_size = 128          # like web.py: with Python's 5, a page that asks for all its files at once loses some

  def handle_error(self, request, client_address):
    if not isinstance(sys.exc_info()[1], CLIENT_DISCONNECTS):
      super().handle_error(request, client_address)
