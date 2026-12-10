// Thin wrapper around the demo server's JSON API.

async function request(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(url, opts);
  } catch {
    throw new ApiError('The demo server is not reachable. Check the connection.', 0);
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) throw new ApiError((data && data.detail) || `Request failed (${res.status})`, res.status);
  return data;
}

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

export const api = {
  config: () => request('GET', 'backend/config'),
  search: (q, sources, k = 15) =>
    request('GET', `backend/search?q=${encodeURIComponent(q)}&sources=${encodeURIComponent(sources.join(','))}&k=${k}`),
  createRun: (payload) => request('POST', 'backend/runs', payload),
  runs: () => request('GET', 'backend/runs'),
  status: (id) => request('GET', `backend/runs/${id}/status`),
  result: (id) => request('GET', `backend/runs/${id}`),
  node: (id, iri) => request('GET', `backend/runs/${id}/node?iri=${encodeURIComponent(iri)}`),
  triples: (id, q, offset, limit = 100) =>
    request('GET', `backend/runs/${id}/triples?q=${encodeURIComponent(q)}&offset=${offset}&limit=${limit}`),
  previewTtl: async (id) => {
    const res = await fetch(`backend/runs/${id}/preview/ttl?lines=160`);
    if (!res.ok) throw new ApiError('Preview not available', res.status);
    return res.text();
  },
  downloadUrl: (id, fmt) => `backend/runs/${id}/download/${fmt}`,
};
