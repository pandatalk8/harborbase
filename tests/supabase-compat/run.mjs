import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';

// Read connection details from stdin so credentials never appear in argv or output.
const target = JSON.parse(readFileSync(0, 'utf8'));
const { createClient } = process.env.SUPABASE_JS_ENTRY
  ? await import(process.env.SUPABASE_JS_ENTRY)
  : await import('@supabase/supabase-js');
const options = { auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false } };
const client = (key = target.anon, auth = {}) => createClient(target.url, key, { auth: { ...options.auth, ...auth } });
const service = client(target.service);
const a = client();
const b = client();
const anon = client();
const nonce = randomUUID().slice(0, 8);
const email = (suffix) => `parity-${nonce}-${suffix}@example.com`;
const password = `Fixture-${randomUUID()}`;
const results = [];
let user;
let note;
let storageReady = false;
let publicStorageReady = false;

async function check(name, action, prerequisite = true) {
  if (!prerequisite) {
    results.push({ name, result: 'blocked', detail: 'fixture prerequisite did not pass' });
    return;
  }
  try {
    await action();
    results.push({ name, result: 'pass' });
  } catch (error) {
    results.push({ name, result: 'fail', detail: String(error.message).split('\n')[0].slice(0, 220) });
  }
}

function ok(result) {
  if (result.error) {
    const code = result.error.code || result.error.statusCode || result.error.context?.status || result.status;
    throw new Error([code, result.error.message].filter(Boolean).join(' '));
  }
  return result.data;
}

async function emailLink(address, type) {
  for (let attempt = 0; attempt < 30; attempt++) {
    const list = await fetch(`${target.mailpit}/api/v1/messages?limit=50`).then(r => r.json());
    for (const metadata of list.messages.filter(mail => mail.To.some(recipient => recipient.Address === address))) {
      const message = await fetch(`${target.mailpit}/api/v1/message/${metadata.ID}`).then(r => r.json());
      const links = [...(message.HTML || '').matchAll(/href="([^"]+)"/g)].map(match => match[1].replaceAll('&amp;', '&'));
      for (const link of links) {
        const url = new URL(link);
        const expected = new URL(`${target.url}/auth/v1/verify`);
        if (url.origin === expected.origin && url.pathname === expected.pathname && url.searchParams.get('type') === type) return url;
      }
    }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error(`Missing ${type} email with a project-scoped verification link`);
}

async function followEmail(address, type) {
  const redirect = await fetch(await emailLink(address, type), { redirect: 'manual' });
  assert.ok([302, 303].includes(redirect.status), `Verify returned ${redirect.status}`);
  return new URL(redirect.headers.get('location'));
}

async function signupAndConfirm(subject, address) {
  const signup = ok(await subject.auth.signUp({ email: address, password }));
  if (target.mailpit) {
    assert.equal(signup.session, null, 'Signup should wait for confirmation');
    const redirect = await followEmail(address, 'signup');
    assert.ok(new URLSearchParams(redirect.hash.slice(1)).has('access_token'), 'Confirmation did not return a session');
  }
  return signup;
}

await check('Auth: signUp + signInWithPassword', async () => {
  await signupAndConfirm(a, email('a'));
  user = ok(await a.auth.signInWithPassword({ email: email('a'), password })).user;
  await signupAndConfirm(b, email('b'));
  ok(await b.auth.signInWithPassword({ email: email('b'), password }));
});
await check('Auth: getUser + refreshSession', async () => {
  assert.equal(ok(await a.auth.getUser()).user.id, user.id);
  assert.ok(ok(await a.auth.refreshSession()).session.access_token);
}, !!user);
await check('Auth: admin listUsers + user lookup', async () => {
  assert.ok(ok(await service.auth.admin.listUsers()).users.some((entry) => entry.id === user.id));
  assert.equal(ok(await service.auth.admin.getUserById(user.id)).user.id, user.id);
}, !!user);

await check('REST: insert + select + filter + single', async () => {
  note = ok(await a.from('parity_notes').insert({ title: `note-${nonce}` }).select().single());
  const row = ok(await a.from('parity_notes').select('id,user_id').eq('id', note.id).single());
  assert.equal(row.user_id, user.id);
}, !!user);
await check('REST: upsert + update + delete', async () => {
  const title = `temp-${nonce}`;
  ok(await a.from('parity_notes').upsert({ title }, { onConflict: 'user_id,title' }));
  const row = ok(await a.from('parity_notes').update({ title: `${title}-updated` }).eq('title', title).select().single());
  ok(await a.from('parity_notes').delete().eq('id', row.id));
  assert.equal(ok(await a.from('parity_notes').select().eq('id', row.id).maybeSingle()), null);
}, !!user);
await check('REST: range + exact count', async () => {
  const result = await a.from('parity_notes').select('id', { count: 'exact' }).order('id').range(0, 0);
  assert.equal(ok(result).length, 1);
  assert.equal(result.count, 1);
}, !!note);
await check('REST: HEAD exact count', async () => {
  const result = await a.from('parity_notes').select('id', { count: 'exact', head: true });
  assert.equal(ok(result), null);
  assert.equal(result.count, 1);
}, !!note);
await check('REST: relationship embedding', async () => {
  ok(await a.from('parity_comments').insert({ note_id: note.id, body: 'child' }));
  const row = ok(await a.from('parity_notes').select('id,parity_comments(body)').eq('id', note.id).single());
  assert.deepEqual(row.parity_comments, [{ body: 'child' }]);
}, !!note);
await check('REST: RPC + auth.uid()', async () => {
  assert.equal(ok(await a.rpc('parity_upper', { input: 'hello' })), 'HELLO');
  assert.equal(note.user_id, user.id);
}, !!note);
await check('REST: migration uses auth.role() and auth.jwt()', async () => {
  const shape = ok(await a.rpc('parity_identity'));
  assert.deepEqual(shape, { uid: user.id, role: 'authenticated', sub: user.id });
}, !!user);
await check('REST: explicit schema selection', async () => {
  assert.deepEqual(ok(await a.schema('parity_extra').from('labels').select()), [{ name: 'fixture' }]);
}, !!user);
await check('REST: RLS and anon denial', async () => {
  assert.deepEqual(ok(await b.from('parity_notes').select('id').eq('id', note.id)), []);
  const publicResult = await anon.from('parity_notes').select('id').eq('id', note.id);
  assert.equal(publicResult.error?.code, '42501');
  const tamper = await a.from('parity_notes').update({ user_id: ok(await b.auth.getUser()).user.id }).eq('id', note.id);
  assert.equal(tamper.status, 403);
}, !!note);
await check('REST: browser CORS preflight', async () => {
  const response = await fetch(`${target.url}/rest/v1/parity_notes`, {
    method: 'OPTIONS',
    headers: {
      Origin: 'http://localhost:3000',
      'Access-Control-Request-Method': 'HEAD',
      'Access-Control-Request-Headers': 'apikey,authorization,accept-profile',
    },
  });
  const methods = response.headers.get('access-control-allow-methods') ?? '';
  const headers = response.headers.get('access-control-allow-headers') ?? '';
  assert.ok(methods.includes('*') || methods.includes('HEAD'), 'HEAD is omitted from CORS');
  assert.ok(headers.includes('*') || headers.toLowerCase().includes('accept-profile'), 'Accept-Profile is omitted from CORS');
});

await check('Functions: invoke and JSON body', async () => {
  const value = ok(await a.functions.invoke('parity-echo', { body: { hello: true } }));
  assert.deepEqual(value.body, { hello: true });
}, !!user);
await check('Functions: path + custom headers + project environment', async () => {
  const token = ok(await a.auth.getSession()).session.access_token;
  const response = await fetch(`${target.url}/functions/v1/parity-echo/subpath`, {
    headers: { apikey: target.anon, Authorization: `Bearer ${token}`, 'x-parity-test': 'yes' },
  });
  const payload = await response.json();
  const observed = { ...payload, header: response.headers.get('x-parity-response') };
  assert.deepEqual(observed, {
    path: '/parity-echo/subpath', body: null, marker: 'yes', hasProjectUrl: true, header: 'present',
  }, `observed ${JSON.stringify(observed)}`);
}, !!user);

await check('Storage: create private bucket', async () => {
  const bucket = await service.storage.getBucket('parity-private');
  if (bucket.error) ok(await service.storage.createBucket('parity-private', { public: false }));
  else assert.equal(bucket.data.public, false);
  storageReady = true;
});
await check('Storage: private upload/list/download/signed URL/RLS/delete', async () => {
  const path = `${user.id}/hello.txt`;
  const bucket = a.storage.from('parity-private');
  ok(await bucket.upload(path, new Blob(['parity content'], { type: 'text/plain' })));
  assert.equal(ok(await bucket.list(user.id))[0].name, 'hello.txt');
  assert.equal(await ok(await bucket.download(path)).text(), 'parity content');
  assert.ok((await b.storage.from('parity-private').download(path)).error);
  const { signedUrl } = ok(await bucket.createSignedUrl(path, 60));
  assert.equal(await (await fetch(signedUrl)).text(), 'parity content');
  ok(await bucket.remove([path]));
}, storageReady && !!user);
await check('Storage: create public bucket', async () => {
  const bucket = await service.storage.getBucket('parity-public');
  if (bucket.error) ok(await service.storage.createBucket('parity-public', { public: true }));
  else assert.equal(bucket.data.public, true);
  publicStorageReady = true;
});
await check('Storage: upload and public URL', async () => {
  const bucket = service.storage.from('parity-public');
  const path = `${nonce}.txt`;
  ok(await bucket.upload(path, new Blob(['public parity'], { type: 'text/plain' })));
  const { publicUrl } = bucket.getPublicUrl(path).data;
  assert.equal(await (await fetch(publicUrl)).text(), 'public parity');
  ok(await bucket.remove([path]));
}, publicStorageReady);

function deadline(promise, message, timeout = 4000) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(message)), timeout); }),
  ]).finally(() => clearTimeout(timer));
}
function subscribe(channel) {
  return deadline(new Promise((resolve, reject) => {
    channel.subscribe((status, error) => {
      if (status === 'SUBSCRIBED') resolve();
      if (status === 'CHANNEL_ERROR' || status === 'TIMED_OUT' || status === 'CLOSED') {
        reject(new Error([status, error?.message].filter(Boolean).join(': ')));
      }
    });
  }), 'Realtime subscription timed out');
}
await check('Realtime: channel, Broadcast and Presence', async () => {
  let receive;
  let presence;
  const payload = new Promise((resolve) => { receive = resolve; });
  const presenceSynced = new Promise((resolve) => { presence = resolve; });
  const topic = `parity-${nonce}`;
  const c1 = a.channel(topic, { config: { broadcast: { ack: true } } });
  const c2 = b.channel(topic, { config: { presence: { key: 'reader' } } });
  c2.on('broadcast', { event: 'hello' }, (event) => receive(event.payload));
  c2.on('presence', { event: 'sync' }, () => {
    if (Object.keys(c2.presenceState()).length) presence();
  });
  try {
    await Promise.all([subscribe(c1), subscribe(c2)]);
    assert.equal(await c1.send({ type: 'broadcast', event: 'hello', payload: { nonce } }), 'ok');
    assert.deepEqual(await deadline(payload, 'Broadcast was not received'), { nonce });
    assert.equal(await c2.track({ role: 'reader' }), 'ok');
    await deadline(presenceSynced, 'Presence was not synced');
  } finally {
    await Promise.allSettled([
      deadline(a.removeChannel(c1), 'channel cleanup timed out'),
      deadline(b.removeChannel(c2), 'channel cleanup timed out'),
    ]);
    a.realtime.disconnect();
    b.realtime.disconnect();
  }
}, !!user);
await check('Realtime: Postgres Changes', async () => {
  const subscriber = client();
  await subscriber.realtime.setAuth(ok(await a.auth.getSession()).session.access_token);
  let receive;
  let ready;
  const change = new Promise((resolve) => { receive = resolve; });
  const connected = new Promise((resolve) => { ready = resolve; });
  const title = `change-${nonce}`;
  const channel = subscriber.channel(`parity-db-${nonce}`).on('system', {}, (event) => {
    if (event.extension === 'postgres_changes' && event.status === 'ok') ready();
  }).on('postgres_changes', {
    event: 'INSERT', schema: 'public', table: 'parity_notes', filter: `user_id=eq.${user.id}`,
  }, (event) => {
    if (event.new.title === title) receive(event);
  });
  try {
    await subscribe(channel);
    await deadline(connected, 'Postgres Changes replication was not ready', 10000);
    ok(await a.from('parity_notes').insert({ title }));
    assert.equal((await deadline(change, 'Postgres Changes event was not received')).new.title, title);
  } finally {
    await deadline(subscriber.removeChannel(channel), 'channel cleanup timed out').catch(() => {});
    subscriber.realtime.disconnect();
  }
}, !!user);

await check('Keys: publishable', async () => {
  const publishable = target.publishable ?? 'sb_publishable_unsupported_fixture';
  const publicResult = await client(publishable).from('parity_notes').select('id').limit(1);
  assert.equal(publicResult.error?.code, '42501', `REST returned ${publicResult.status}/${publicResult.error?.code}`);
}, !!note);
await check('Keys: secret', async () => {
  const secret = target.secret ?? 'sb_secret_unsupported_fixture';
  assert.ok(ok(await client(secret).from('parity_notes').select('id').limit(1)).length);
}, !!note);
await check('Keys: publishable with signed-in user and RLS', async () => {
  assert.ok(target.publishable, 'Target has no publishable key');
  const userClient = client(target.publishable);
  ok(await userClient.auth.signInWithPassword({ email: email('a'), password }));
  assert.equal(ok(await userClient.from('parity_notes').select('id').eq('id', note.id).single()).id, note.id);
}, !!note);
await check('Keys: browser secret key rejected', async () => {
  assert.ok(target.secret, 'Target has no secret key');
  const response = await fetch(`${target.url}/rest/v1/parity_notes?select=id`, {
    headers: { apikey: target.secret, Authorization: `Bearer ${target.secret}`, 'user-agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/127.0.0.0 Safari/537.36' },
  });
  assert.equal(response.status, 401, `Browser-style request status: ${response.status}`);
}, !!note);
if (target.mailpit) {
  await check('Auth: email magic link and PKCE session exchange', async () => {
    const address = email('magic');
    ok(await service.auth.admin.createUser({ email: address, password, email_confirm: true }));
    const otpClient = client(target.publishable || target.anon, { flowType: 'pkce' });
    ok(await otpClient.auth.signInWithOtp({ email: address }));
    const redirect = await followEmail(address, 'magiclink');
    const code = redirect.searchParams.get('code');
    assert.ok(code, 'Magic link callback did not return a PKCE code');
    assert.equal(ok(await otpClient.auth.exchangeCodeForSession(code)).user.email, address);
    assert.ok((await otpClient.auth.exchangeCodeForSession(code)).error, 'PKCE code was reusable');
  });
  await check('Auth: password reset email and new password', async () => {
    const address = email('recovery');
    ok(await service.auth.admin.createUser({ email: address, password, email_confirm: true }));
    const recovery = client(target.publishable || target.anon, { flowType: 'pkce' });
    ok(await recovery.auth.resetPasswordForEmail(address));
    const redirect = await followEmail(address, 'recovery');
    const code = redirect.searchParams.get('code');
    assert.ok(code, 'Recovery callback did not return a PKCE code');
    ok(await recovery.auth.exchangeCodeForSession(code));
    const newPassword = `Changed-${randomUUID()}`;
    ok(await recovery.auth.updateUser({ password: newPassword }));
    assert.ok((await recovery.auth.signInWithPassword({ email: address, password })).error);
    ok(await recovery.auth.signInWithPassword({ email: address, password: newPassword }));
  });
}
await check('Auth: signOut', async () => {
  ok(await a.auth.signOut());
  assert.equal(ok(await a.auth.getSession()).session, null);
}, !!user);

console.log(JSON.stringify(results, null, 2));
