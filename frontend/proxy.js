/**
 * Lightweight reverse proxy that sits on port 3000 (what Pangolin connects to).
 * Routes WebSocket upgrade requests on /ws/* to FastAPI (:5000),
 * and everything else to Next.js (:3001).
 *
 * Managed by PM2 via ecosystem.config.js.
 */
const http = require('http');
const net = require('net');
const { URL } = require('url');

const NEXTJS_PORT = 3001;
const FASTAPI_PORT = 5000;
const LISTEN_PORT = parseInt(process.env.PROXY_PORT || '3000', 10);
const HOST = process.env.HOSTNAME || '0.0.0.0';
const HTTP_TIMEOUT_MS = parseInt(process.env.PROXY_HTTP_TIMEOUT_MS || '60000', 10);
const SSE_TIMEOUT_MS = parseInt(process.env.PROXY_SSE_TIMEOUT_MS || '300000', 10);
const WS_IDLE_TIMEOUT_MS = parseInt(process.env.PROXY_WS_IDLE_TIMEOUT_MS || '300000', 10);

const DEFAULT_ALLOWED_ORIGINS = [
  'https://homma-research.homma.casa',
  'http://localhost:3000',
  'http://127.0.0.1:3000',
];

const ALLOWED_ORIGINS = new Set(
  (process.env.ALLOWED_ORIGINS || DEFAULT_ALLOWED_ORIGINS.join(','))
    .split(',')
    .map((o) => o.trim().toLowerCase())
    .filter(Boolean)
);

const ALLOWED_HOSTS = new Set(
  Array.from(ALLOWED_ORIGINS)
    .map((o) => {
      try {
        return new URL(o).host.toLowerCase();
      } catch {
        return null;
      }
    })
    .filter(Boolean)
);

const TRUSTED_UPSTREAM_IPS = new Set(
  (process.env.PROXY_TRUSTED_UPSTREAM_IPS || '127.0.0.1,::1,::ffff:127.0.0.1')
    .split(',')
    .map((ip) => ip.trim().toLowerCase())
    .filter(Boolean)
);

const STRIPPABLE_IDENTITY_HEADERS = new Set([
  'remote-user',
  'x-pangolin-user',
  'x-forwarded-user',
  'x-auth-user',
  'x-proxy-secret',
  'x-forwarded-for',
  'x-forwarded-proto',
]);

function isTrustedUpstreamPeer(remoteAddress) {
  if (!remoteAddress) return false;
  return TRUSTED_UPSTREAM_IPS.has(String(remoteAddress).trim().toLowerCase());
}

function sanitizeHeaderValue(val) {
  return String(val ?? '').replace(/[\r\n]+/g, ' ');
}

function sanitizeForwardHeaders(headers, remoteAddress) {
  const trusted = isTrustedUpstreamPeer(remoteAddress);
  const out = {};
  for (const [key, value] of Object.entries(headers || {})) {
    const lower = key.toLowerCase();
    if (!trusted && STRIPPABLE_IDENTITY_HEADERS.has(lower)) {
      continue;
    }
    out[key] = Array.isArray(value)
      ? value.map(sanitizeHeaderValue)
      : sanitizeHeaderValue(value);
  }
  return out;
}

function isStreamingRoute(url) {
  if (!url) return false;
  const pathname = url.split('?')[0];
  return pathname.startsWith('/api/') && pathname.endsWith('/stream');
}

function getTarget(url) {
  if (url && (url.startsWith('/ws/') || isStreamingRoute(url))) {
    return { host: '127.0.0.1', port: FASTAPI_PORT };
  }
  return { host: '127.0.0.1', port: NEXTJS_PORT };
}

function isAllowedOrigin(originHeader, hostHeader) {
  const normHost = hostHeader ? String(hostHeader).trim().toLowerCase() : '';
  if (!originHeader) {
    // Allow non-browser clients omitting Origin only when Host is explicitly allowlisted
    return Boolean(normHost && ALLOWED_HOSTS.has(normHost));
  }
  let parsed;
  try {
    parsed = new URL(originHeader);
  } catch {
    return false;
  }
  const normalized = parsed.origin.toLowerCase();
  if (ALLOWED_ORIGINS.has(normalized)) {
    return true;
  }
  return false;
}

// ─── HTTP proxy ────────────────────────────────────────────────
function proxyRequest(clientReq, clientRes) {
  const target = getTarget(clientReq.url);
  const streaming = isStreamingRoute(clientReq.url);
  const timeoutMs = streaming ? SSE_TIMEOUT_MS : HTTP_TIMEOUT_MS;
  const remoteAddress = clientReq.socket && clientReq.socket.remoteAddress;
  const forwardHeaders = sanitizeForwardHeaders(clientReq.headers, remoteAddress);

  const opts = {
    hostname: target.host,
    port: target.port,
    path: clientReq.url,
    method: clientReq.method,
    headers: forwardHeaders,
    timeout: timeoutMs,
  };

  const upstream = http.request(opts, (upstreamRes) => {
    clientRes.writeHead(upstreamRes.statusCode, upstreamRes.headers);
    if (streaming && typeof clientRes.flushHeaders === 'function') {
      clientRes.flushHeaders();
    }
    upstreamRes.pipe(clientRes, { end: true });
  });

  upstream.setTimeout(timeoutMs, () => {
    console.error(`[proxy] HTTP timeout → ${target.host}:${target.port}${clientReq.url}`);
    upstream.destroy();
    if (!clientRes.headersSent) {
      clientRes.writeHead(504, { 'Content-Type': 'text/plain' });
    }
    clientRes.end('Gateway Timeout');
  });

  upstream.on('error', (err) => {
    console.error(`[proxy] HTTP error → ${target.host}:${target.port}${clientReq.url}: ${err.message}`);
    if (!clientRes.headersSent) {
      clientRes.writeHead(502, { 'Content-Type': 'text/plain' });
    }
    clientRes.end('Bad Gateway');
  });

  clientReq.on('aborted', () => {
    upstream.destroy();
  });

  clientReq.pipe(upstream, { end: true });
}

// ─── WebSocket / Upgrade proxy (raw TCP tunnel) ────────────────
function proxyUpgrade(clientReq, clientSocket, head) {
  const origin = clientReq.headers.origin;
  const host = clientReq.headers.host;

  if (!isAllowedOrigin(origin, host)) {
    console.warn(`[proxy] Rejected WS upgrade from disallowed Origin: ${origin || '<none>'}`);
    clientSocket.write('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
    clientSocket.destroy();
    return;
  }

  const target = getTarget(clientReq.url);
  const remoteAddress = clientReq.socket && clientReq.socket.remoteAddress;
  const trustedPeer = isTrustedUpstreamPeer(remoteAddress);
  const safeUrl = sanitizeHeaderValue(clientReq.url);
  if (safeUrl !== clientReq.url || !safeUrl.startsWith('/')) {
    clientSocket.write('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
    clientSocket.destroy();
    return;
  }

  const upstream = net.connect(target.port, target.host, () => {
    // Reconstruct the HTTP upgrade request to send to upstream
    const reqLine = `${clientReq.method} ${safeUrl} HTTP/${clientReq.httpVersion}\r\n`;
    let headerStr = '';
    const raw = clientReq.rawHeaders;
    for (let i = 0; i < raw.length; i += 2) {
      const name = sanitizeHeaderValue(raw[i]);
      const val = sanitizeHeaderValue(raw[i + 1]);
      if (!trustedPeer && STRIPPABLE_IDENTITY_HEADERS.has(name.toLowerCase())) {
        continue;
      }
      headerStr += `${name}: ${val}\r\n`;
    }
    upstream.write(reqLine + headerStr + '\r\n');
    if (head && head.length) upstream.write(head);

    // Bi-directional pipe
    upstream.pipe(clientSocket);
    clientSocket.pipe(upstream);
  });

  const cleanup = () => {
    if (!upstream.destroyed) upstream.destroy();
    if (!clientSocket.destroyed) clientSocket.destroy();
  };

  upstream.setTimeout(WS_IDLE_TIMEOUT_MS, () => {
    console.warn(`[proxy] WS upstream idle timeout → ${target.host}:${target.port}`);
    cleanup();
  });

  clientSocket.setTimeout(WS_IDLE_TIMEOUT_MS, () => {
    console.warn('[proxy] WS client idle timeout');
    cleanup();
  });

  upstream.on('error', (err) => {
    console.error(`[proxy] WS upgrade error → ${target.host}:${target.port}: ${err.message}`);
    if (!clientSocket.destroyed) {
      clientSocket.end('HTTP/1.1 502 Bad Gateway\r\n\r\n');
    }
    cleanup();
  });

  clientSocket.on('error', (err) => {
    console.error(`[proxy] client socket error: ${err.message}`);
    cleanup();
  });

  upstream.on('close', cleanup);
  clientSocket.on('close', cleanup);
}

// ─── Start ─────────────────────────────────────────────────────
if (require.main === module) {
  const server = http.createServer(proxyRequest);
  server.requestTimeout = HTTP_TIMEOUT_MS;
  server.headersTimeout = Math.min(HTTP_TIMEOUT_MS, 30000);
  server.on('upgrade', proxyUpgrade);

  server.listen(LISTEN_PORT, HOST, () => {
    console.log(`[proxy] listening on ${HOST}:${LISTEN_PORT}`);
    console.log(`[proxy]   /ws/* → 127.0.0.1:${FASTAPI_PORT}`);
    console.log(`[proxy]   /*    → 127.0.0.1:${NEXTJS_PORT}`);
  });
}

module.exports = {
  getTarget,
  isAllowedOrigin,
  isTrustedUpstreamPeer,
  sanitizeForwardHeaders,
  proxyRequest,
  proxyUpgrade,
};
