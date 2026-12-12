import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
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
  try {
    await until(new Promise((resolve, reject) => {
      channel.subscribe((status, error) => {
        lastStatus = error ? `${status}: ${error.message}` : status;
        if (status === 'SUBSCRIBED') {
          resolve();
        } else if (status === 'CHANNEL_ERROR' && error?.cause?.reason) {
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

async function createMember(target, admin, name, canWrite, enrolled = true) {
  const email = `realtime-${nonce}-${name}@example.com`;
  const password = `Test-${randomUUID()}!`;
  const { user } = ok(await admin.auth.admin.createUser({ email, password, email_confirm: true }));
  if (enrolled) {
    ok(await admin.from('parity_private_members').insert({
      topic, user_id: user.id, may_broadcast: canWrite, may_track_presence: canWrite,
    }));
  }
  const client = app(target);
  const { session } = ok(await client.auth.signInWithPassword({ email, password }));
  await client.realtime.setAuth(session.access_token);
  return { client, user, jwt: session.access_token };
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
} catch (error) {
  results.push({ name: 'Private channel: prepare project users', result: 'fail', detail: safeDetail(error) });
} finally {
  for (const client of clients) client.realtime.disconnect();
}

console.log(JSON.stringify(results, null, 2));
