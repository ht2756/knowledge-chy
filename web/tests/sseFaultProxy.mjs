import http from 'node:http'

// Fault injection at the transport boundary: close real SSE sockets while the
// application continues using native EventSource and the real API/event log.
export async function createSseFaultProxy(baseUrl) {
  const target = new URL(baseUrl)
  const streams = new Set()
  const attempts = []
  let disconnected = false
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, target)
    if (req.method !== 'GET' || !/^\/api\/v1\/cases\/\d+\/events$/.test(url.pathname)) {
      res.writeHead(404).end()
      return
    }
    const cors = { 'access-control-allow-origin': target.origin, 'access-control-allow-credentials': 'true' }
    attempts.push({ path: url.pathname, cursor: req.headers['last-event-id'] || url.searchParams.get('last_event_id'),
      blocked: disconnected })
    if (disconnected) {
      res.writeHead(503, cors).end()
      return
    }
    const upstream = http.request(url, { headers: { ...req.headers, host: target.host } }, (response) => {
      res.writeHead(response.statusCode, { ...response.headers, ...cors })
      response.pipe(res)
    })
    const stream = { upstream, res }
    streams.add(stream)
    res.on('close', () => { streams.delete(stream); upstream.destroy() })
    upstream.on('error', () => res.destroy())
    upstream.end()
  })
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
  return {
    origin: `http://127.0.0.1:${server.address().port}`,
    attempts,
    get connections() { return streams.size },
    disconnect() {
      disconnected = true
      for (const { upstream, res } of streams) { upstream.destroy(); res.destroy() }
    },
    resume() { disconnected = false },
    async close() {
      for (const { upstream, res } of streams) { upstream.destroy(); res.destroy() }
      server.closeAllConnections()
      await new Promise((resolve) => server.close(resolve))
    }
  }
}
