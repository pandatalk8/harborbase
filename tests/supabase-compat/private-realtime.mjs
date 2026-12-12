import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';

const [primary, peer] = JSON.parse(readFileSync(0, 'utf8'));
const { createClient } = process.env.SUPABASE_JS_ENTRY
  ? await import(process.env.SUPABASE_JS_ENTRY)
  : await import('@supabase/supabase-js');
const timeout = 20000;
const options = {
  auth: { persistSession: false, autoRefreshToken: false, detectSessionInUrl: false },
  realtime: { timeout },
};
const nonce = randomUUID().slice(0, 8);
const topic = `parity-private-${nonce}`;
const clients = new Set();
const results = [];
const subscriptionUpdates = new WeakMap();

function app(target, key = target.publishable || target.anon, extra = {}) {
  const client = createClient(target.url, key, { ...options, ...extra });
  clients.add(client);
  return client;
}

function ok(result) {
  if (result.error) throw new Error(`${result.error.code || result.error.status || 'SDK'}: ${result.error.message}`);
  return result.data;
}

function until(promise, description, limit = timeout) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(description)), limit); }),
  ]).finally(() => clearTimeout(timer));
}

async function join(channel) {
  let lastStatus = 'No subscription response';
  const updates = [];
  subscriptionUpdates.set(channel, updates);
  try {
    await until(new Promise((resolve, reject) => {
      channel.subscribe((status, error) => {
        lastStatus = error ? `${status}: ${error.message}` : status;
        const cause = error?.cause;
        const reason = typeof cause?.code === 'number' ? undefined : cause?.reason;
        updates.push({ status, reason });
        if (status === 'SUBSCRIBED') {
          resolve();
        } else if (status === 'CHANNEL_ERROR' && reason) {
          reject(new Error(lastStatus));
        }
      });
    }), 'Timed out waiting for an explicit channel join result', 2 * timeout);
  } catch (error) {
    if (error.message === lastStatus) throw error;
    throw new Error(`${error.message}. Last status: ${lastStatus}`);
  }
}

function privateChannel(client, suffix = '') {
  return client.channel(topic + suffix, { config: { private: true, broadcast: { ack: true }, presence: { enabled: true } } });
}

function broadcast(channel, event, value) {
  return channel.send({ type: 'broadcast', event, payload: { value } });
}

function fingerprint(token) {
  return createHash('sha256').update(token).digest('hex');
}

function watchTransport() {
  const authFrames = [];
  let socket;
  class Transport extends WebSocket {
    constructor(...args) {
      super(...args);
      socket = this;
    }

    send(data) {
      if (typeof data === 'string') {
        const frame = JSON.parse(data);
        const [, , channel, event, payload] = Array.isArray(frame)
          ? frame : [null, null, frame.topic, frame.event, frame.payload];
        if ((event === 'phx_join' || event === 'access_token') && typeof payload?.access_token === 'string') {
          authFrames.push({ socket: this, channel, event, token: fingerprint(payload.access_token) });
        }
      }
      super.send(data);
    }
  }
  return { Transport, authFrames, current: () => socket };
}

async function createMember(target, admin, name, canWrite, enrolled = true) {
  const email = `realtime-${nonce}-${name}@example.com`;
  const password = `Test-${randomUUID()}!`;
  const { user } = ok(await admin.auth.admin.createUser({ email, password, email_confirm: true }));
  if (enrolled) {
    ok(await admin.from('parity_private_members').insert({
      topic, user_id: user.id, may_broadcast: canWrite, may_track_presence: canWrite,
    }));
  }
  const transport = watchTransport();
  const client = app(target, undefined, { realtime: { timeout, transport: transport.Transport } });
  const { session } = ok(await client.auth.signInWithPassword({ email, password }));
  await client.realtime.setAuth(session.access_token);
  return { client, user, jwt: session.access_token, transport };
}

function safeDetail(error) {
  return String(error.message).replace(/\s+/g, ' ')
    .replace(/(?:eyJ|sb_(?:publishable|secret)_)[\w.-]+/g, '[redacted]').slice(0, 360);
}

async function record(name, action) {
  try {
    await action();
    results.push({ name, result: 'pass' });
  } catch (error) {
    results.push({ name, result: 'fail', detail: safeDetail(error) });
  }
}

async function denied(channel, reason) {
  try {
    await assert.rejects(join(channel), error => {
      assert.match(error.message, /^CHANNEL_ERROR:/i);
      assert.match(error.message, reason);
      return true;
    });
  } finally {
    await channel.unsubscribe();
  }
}

async function quietPeriod(ms = 850) {
  await new Promise(resolve => setTimeout(resolve, ms));
}

async function waitFor(check, description, limit = 2 * timeout) {
  const deadline = performance.now() + limit;
  while (performance.now() < deadline) {
    const value = check();
    if (value) return value;
    await quietPeriod(50);
  }
  throw new Error(description);
}

function dropTransport(transport) {
  const socket = transport.current();
  assert.equal(socket?.readyState, WebSocket.OPEN, 'The test socket was not connected before the interruption');
  socket.close(4000, 'test interruption');
  return socket;
}

async function expectRejoin(member, channel, expected) {
  const updates = subscriptionUpdates.get(channel);
  const offset = updates.length;
  const oldSocket = dropTransport(member.transport);
  const result = await waitFor(() => {
    const socket = member.transport.current();
    if (socket === oldSocket || socket.readyState !== WebSocket.OPEN) return;
    return updates.slice(offset).find(update =>
      update.status === 'SUBSCRIBED' || (update.status === 'CHANNEL_ERROR' && update.reason));
  }, 'The SDK did not report a join result on a new socket');
  if (expected === 'SUBSCRIBED') assert.equal(result.status, expected, result.reason);
  else {
    assert.equal(result.status, 'CHANNEL_ERROR', 'The revoked member rejoined the private channel');
    assert.match(result.reason, expected);
  }
}

async function refreshOnSocket(member) {
  const socket = member.transport.current();
  assert.equal(socket?.readyState, WebSocket.OPEN);
  const { session } = ok(await member.client.auth.refreshSession());
  assert.ok(session.access_token !== member.jwt, 'Auth did not issue a different access JWT');
  const token = fingerprint(session.access_token);
  await waitFor(() => member.transport.authFrames.some(frame => frame.socket === socket
    && frame.channel === `realtime:${topic}` && frame.event === 'access_token' && frame.token === token),
    'The SDK did not send the refreshed access JWT on the existing socket');
  member.jwt = session.access_token;
  return { socket, token };
}

async function revokeMember(admin, member) {
  const rows = ok(await admin.from('parity_private_members').delete()
    .eq('topic', topic).eq('user_id', member.user.id).select('user_id'));
  assert.equal(rows.length, 1, 'The fixture did not revoke exactly one membership');
}

const admin = app(primary, primary.service);
const peerAdmin = app(peer, peer.service);
const permissionDenied = /permission|unauthori[sz]ed|forbidden|you do not have/i;
try {
  const owner = await createMember(primary, admin, 'owner', true);
  const reader = await createMember(primary, admin, 'reader', false);
  const outsider = await createMember(primary, admin, 'outsider', false, false);
  const peerOwner = await createMember(peer, peerAdmin, 'owner', true);
  const peerReader = await createMember(peer, peerAdmin, 'reader', false);

  const ownerChannel = privateChannel(owner.client);
  const readerChannel = privateChannel(reader.client);
  const peerSender = privateChannel(peerOwner.client);
  const peerReceiver = privateChannel(peerReader.client);
  let primaryReceive, ownCrossReceive, peerReceive, presenceReceive;
  const primaryDelivery = new Promise(resolve => { primaryReceive = resolve; });
  const primaryCrossDelivery = new Promise(resolve => { ownCrossReceive = resolve; });
  const peerDelivery = new Promise(resolve => { peerReceive = resolve; });
  const presenceDelivery = new Promise(resolve => { presenceReceive = resolve; });
  const received = { primary: [], peer: [], owner: [] };
  const presence = [];
  let primaryJoined = false;

  readerChannel.on('broadcast', { event: 'private-message' }, ({ payload }) => {
    received.primary.push(payload.value);
    if (payload.value === 'primary') primaryReceive();
    if (payload.value === 'primary-cross') ownCrossReceive();
  });
  peerReceiver.on('broadcast', { event: 'private-message' }, ({ payload }) => {
    received.peer.push(payload.value);
    if (payload.value === 'peer') peerReceive();
  });
  ownerChannel.on('broadcast', { event: 'unauthorized-write' }, ({ payload }) => received.owner.push(payload.value));
  readerChannel.on('presence', { event: 'sync' }, () => {
    if (Object.values(readerChannel.presenceState()).flat().some(entry => entry.marker === 'owner')) presenceReceive();
  });
  ownerChannel.on('presence', { event: 'sync' }, () => {
    presence.push(...Object.values(ownerChannel.presenceState()).flat().map(entry => entry.marker));
  });

  await record('Private channel: members receive broadcast and presence', async () => {
    await Promise.all([join(ownerChannel), join(readerChannel)]);
    primaryJoined = true;
    assert.equal(await broadcast(ownerChannel, 'private-message', 'primary'), 'ok');
    assert.equal(await ownerChannel.track({ marker: 'owner' }), 'ok');
    await until(Promise.all([primaryDelivery, presenceDelivery]), 'Authorized broadcast or presence was not delivered');
  });

  await record('Private channel: read-only member cannot send or track', async () => {
    assert.ok(primaryJoined, 'The authorized control channels did not join');
    await until(Promise.all([
      broadcast(readerChannel, 'unauthorized-write', 'reader'),
      readerChannel.track({ marker: 'reader' }),
    ]), 'Read-only operations did not terminate', timeout + 1000);
    await quietPeriod(2000);
    assert.deepEqual(received.owner, []);
    assert.ok(!presence.includes('reader'), 'Read-only presence was visible');
    assert.ok((await reader.client.from('parity_private_members').insert({
      topic: `${topic}-new`, user_id: reader.user.id, may_broadcast: true, may_track_presence: true,
    })).error, 'Reader could create membership');
  });

  await record('Private channel: denied for authenticated non-member', async () => {
    await denied(privateChannel(outsider.client), permissionDenied);
  });

  await record('Private channel: denied for anonymous client', async () => {
    await denied(privateChannel(app(primary)), permissionDenied);
  });

  await record('Private channel: membership cannot authorize a different topic', async () => {
    await denied(privateChannel(owner.client, '-other'), permissionDenied);
  });

  await record('Private channel: same topic is isolated across projects', async () => {
    assert.ok(primaryJoined, 'The authorized primary control channels did not join');
    await Promise.all([join(peerSender), join(peerReceiver)]);
    assert.equal(await broadcast(ownerChannel, 'private-message', 'primary-cross'), 'ok');
    assert.equal(await broadcast(peerSender, 'private-message', 'peer'), 'ok');
    await until(Promise.all([primaryCrossDelivery, peerDelivery]), 'A project did not receive its own control broadcast');
    await quietPeriod();
    assert.ok(!received.primary.includes('peer'), 'Peer event reached the primary project');
    assert.ok(!received.peer.includes('primary-cross'), 'Primary event reached the peer project');
  });

  await record('Private channel: foreign user JWT is rejected', async () => {
    // Membership alone would authorize this subject if the foreign signature were trusted.
    ok(await admin.from('parity_private_members').insert({
      topic, user_id: peerOwner.user.id, may_broadcast: true, may_track_presence: true,
    }));
    const foreign = app(primary, primary.publishable || primary.anon, { accessToken: async () => peerOwner.jwt });
    await foreign.realtime.setAuth(peerOwner.jwt);
    await denied(privateChannel(foreign), /signature|jwtsignererror|invalidtoken|invalid (?:token|jwt)/i);
  });

  async function deliverToReader(value) {
    assert.equal(await broadcast(ownerChannel, 'private-message', value), 'ok');
    await waitFor(() => received.primary.includes(value), `Reader did not receive ${value}`);
  }

  await record('Private channel reconnect: member access and read-only restrictions are preserved', async () => {
    assert.ok(primaryJoined, 'The authorized control channels did not join');
    await Promise.all([
      expectRejoin(owner, ownerChannel, 'SUBSCRIBED'),
      expectRejoin(reader, readerChannel, 'SUBSCRIBED'),
    ]);
    await deliverToReader('after-reconnect');
    assert.equal(await ownerChannel.track({ marker: 'owner-reconnected' }), 'ok');
    await waitFor(
      () => Object.values(readerChannel.presenceState()).flat().some(entry => entry.marker === 'owner-reconnected'),
      'Reader did not receive Presence after reconnect',
    );
    await until(Promise.all([
      broadcast(readerChannel, 'unauthorized-write', 'reader-reconnected'),
      readerChannel.track({ marker: 'reader-reconnected' }),
    ]), 'Read-only operations after reconnect did not terminate', timeout + 1000);
    await quietPeriod(2000);
    assert.ok(!received.owner.includes('reader-reconnected'), 'Read-only Broadcast was delivered after reconnect');
    assert.ok(!presence.includes('reader-reconnected'), 'Read-only Presence was delivered after reconnect');
    await deliverToReader('reader-control-after-denials');
  });

  await record('Private channel refresh: a new JWT preserves access and is used on reconnect', async () => {
    assert.ok(primaryJoined, 'The authorized control channels did not join');
    const { socket, token } = await refreshOnSocket(reader);
    await deliverToReader('after-token-refresh');
    assert.ok(reader.transport.current() === socket, 'The socket changed during token refresh');
    await expectRejoin(reader, readerChannel, 'SUBSCRIBED');
    assert.ok(reader.transport.authFrames.some(frame => frame.socket === reader.transport.current()
      && frame.channel === `realtime:${topic}` && frame.event === 'phx_join' && frame.token === token),
      'The rejoin did not use the refreshed access JWT');
    await deliverToReader('after-refresh-and-reconnect');
  });

  await record('Private channel reconnect: a revoked member is refused on a new socket', async () => {
    const revoked = await createMember(primary, admin, 'revoked-before-rejoin', false);
    const channel = privateChannel(revoked.client);
    const delivered = [];
    channel.on('broadcast', { event: 'private-message' }, ({ payload }) => delivered.push(payload.value));
    try {
      await join(channel);
      await deliverToReader('before-reconnect-revocation');
      await waitFor(() => delivered.includes('before-reconnect-revocation'), 'Revocation fixture did not receive its initial broadcast');
      await revokeMember(admin, revoked);
      await expectRejoin(revoked, channel, permissionDenied);
      await deliverToReader('after-reconnect-revocation');
      await quietPeriod();
      assert.ok(!delivered.includes('after-reconnect-revocation'), 'Revoked member received a broadcast after rejoin was denied');
    } finally {
      await channel.unsubscribe();
    }
  });

  await record('Private channel refresh: a revoked member loses access on the existing socket', async () => {
    await deliverToReader('before-live-revocation');
    const systemErrors = [];
    readerChannel.on('system', {}, event => {
      if (event.status === 'error') systemErrors.push(event.message);
    });
    const updateOffset = subscriptionUpdates.get(readerChannel).length;
    await revokeMember(admin, reader);
    await refreshOnSocket(reader);
    await waitFor(() => systemErrors.some(message => permissionDenied.test(message)),
      'The refreshed channel did not report a permission error');
    await waitFor(() => subscriptionUpdates.get(readerChannel).slice(updateOffset).some(update => update.status === 'CLOSED'),
      'The revoked channel stayed open after refresh');
    assert.equal(await broadcast(ownerChannel, 'private-message', 'after-live-revocation'), 'ok');
    await quietPeriod(2000);
    assert.ok(!received.primary.includes('after-live-revocation'), 'Revoked member received a broadcast after refresh');
  });
} catch (error) {
  results.push({ name: 'Private channel: prepare project users', result: 'fail', detail: safeDetail(error) });
} finally {
  for (const client of clients) client.realtime.disconnect();
}

console.log(JSON.stringify(results, null, 2));
