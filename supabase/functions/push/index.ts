// Sends a push to nigel's phone(s). Called only by the database (supabase/push.sql), never by the app.
// Secrets: VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, PUSH_SECRET. "Verify JWT" must be off: PUSH_SECRET does that job.
// No libraries: Web Push encryption (RFC 8291) and its signed header (RFC 8292) use the built-in crypto.
const APP_URL = 'https://nigelchurch.github.io/expenses/';
const MAX_BYTES = 3900; // push services accept about 4 KB

const utf8 = s => new TextEncoder().encode(s);
const fromB64 = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
const toB64 = b => btoa(String.fromCharCode(...b)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const join = (...parts) => Uint8Array.from(parts.flatMap(p => [...p]));

async function hkdf(salt, key, info, length) {
  const k = await crypto.subtle.importKey('raw', key, 'HKDF', false, ['deriveBits']);
  return new Uint8Array(await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info }, k, length * 8));
}

async function encrypt(phone, text) {
  const EC = { name: 'ECDH', namedCurve: 'P-256' };
  const theirs = fromB64(phone.p256dh);
  const mine = await crypto.subtle.generateKey(EC, true, ['deriveBits']);
  const minePublic = new Uint8Array(await crypto.subtle.exportKey('raw', mine.publicKey));
  const shared = new Uint8Array(await crypto.subtle.deriveBits(
    { name: 'ECDH', public: await crypto.subtle.importKey('raw', theirs, EC, false, []) }, mine.privateKey, 256));
  const ikm = await hkdf(fromB64(phone.auth), shared, join(utf8('WebPush: info\0'), theirs, minePublic), 32);
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const key = await crypto.subtle.importKey('raw', await hkdf(salt, ikm, utf8('Content-Encoding: aes128gcm\0'), 16), 'AES-GCM', false, ['encrypt']);
  const iv = await hkdf(salt, ikm, utf8('Content-Encoding: nonce\0'), 12);
  const sealed = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, join(utf8(text), [2])));
  return join(salt, [0, 0, 16, 0], [minePublic.length], minePublic, sealed); // [0,0,16,0] = record size 4096
}

async function signedHeader(endpoint) {
  const pub = Deno.env.get('VAPID_PUBLIC_KEY').trim(), raw = fromB64(pub);
  const key = await crypto.subtle.importKey('jwk', {
    kty: 'EC', crv: 'P-256', x: toB64(raw.slice(1, 33)), y: toB64(raw.slice(33, 65)), d: Deno.env.get('VAPID_PRIVATE_KEY').trim(),
  }, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign']);
  const part = o => toB64(utf8(JSON.stringify(o)));
  const claims = { aud: new URL(endpoint).origin, exp: Math.floor(Date.now() / 1000) + 12 * 3600, sub: APP_URL };
  const unsigned = `${part({ typ: 'JWT', alg: 'ES256' })}.${part(claims)}`;
  const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key, utf8(unsigned));
  return `vapid t=${unsigned}.${toB64(new Uint8Array(sig))}, k=${pub}`;
}

async function send(phone, text) {
  const res = await fetch(phone.endpoint, {
    method: 'POST',
    headers: {
      Authorization: await signedHeader(phone.endpoint),
      'Content-Encoding': 'aes128gcm', 'Content-Type': 'application/octet-stream',
      TTL: '259200',     // phone off: keep trying for 3 days
      Urgency: 'high',   // wake a sleeping phone
      Topic: 'waiting',  // only the latest is kept for a phone that is off (each one carries the full list)
    },
    body: await encrypt(phone, text),
  });
  if (!res.ok) console.error(`Push service said ${res.status}: ${(await res.text()).slice(0, 200)}`);
  return res.status;
}

Deno.serve(async req => {
  const secret = Deno.env.get('PUSH_SECRET')?.trim();
  if (!secret || req.headers.get('x-push-secret') !== secret) return new Response('Not allowed', { status: 401 });
  const { phones, ...message } = await req.json();
  while (message.items.length > 1 && utf8(JSON.stringify(message)).length > MAX_BYTES) message.items.pop(); // oldest last
  const text = JSON.stringify(message);
  const results = await Promise.all(phones.map(p => send(p, text).catch(e => { console.error(String(e)); return 0; })));
  return Response.json({ sent: results }); // 201 = accepted, 410 = that phone has since turned notifications off
});
