Deno.serve(async (request) => {
  const url = new URL(request.url);
  return Response.json({
    path: url.pathname,
    body: request.method === 'POST' ? await request.json() : null,
    marker: request.headers.get('x-parity-test'),
    hasProjectUrl: Boolean(Deno.env.get('SUPABASE_URL')),
  }, { headers: { 'x-parity-response': 'present' } });
});
