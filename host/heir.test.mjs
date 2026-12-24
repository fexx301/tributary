// The program outlives its own server: which machine may be made again, when, and that no two ever go on. Against the SDK's own fake
// control plane, with three workers whose fate the tests decide.
import assert from "node:assert/strict";
import { once } from "node:events";
import { afterEach, test } from "node:test";
import { connect } from "virtax";
import { control as fake } from "virtax/testing";
import { serve } from "./service.mjs";

const open = [];
const control = async (options) => { const cluster = await fake(options); open.push(cluster); return cluster; };
afterEach(async () => { for (const cluster of open.splice(0)) await Promise.race([cluster.close(), new Promise((r) => setTimeout(r, 1000).unref())]).catch(() => {}); });

const HEIRS = /-heir-/;
// A machine that was forked in round 7 and then is not reached any more: three workers, with a service beside each
async function orphaned({ copies: wanted = 2, slow = 0, net = {}, options = {} } = {}) { // slow: ms that each call to the cluster takes. The same for all, so that they stay in step
  const cluster = await control({}), client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const made = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network, ...net })] });
  const world = { before: {}, after: {}, client, network, boots: new Map(), dead: new Set(), on: new Map([[made.id, "one"]]), as: new Map(), lines: [], servers: [], asks: {} };
  const seen = (machine) => ({ ...machine, on: world.on.get(machine.id) ?? machine.on, wanted: machine.wanted, ...world.as.get(machine.id) });
  const late = () => slow && new Promise((r) => setTimeout(r, slow));
  const over = (of, changed) => new Proxy(of, { get: (_, key) => changed[key] ?? (typeof of[key] === "function" ? of[key].bind(of) : of[key]) });
  // What a test does before or after a call of one service to the cluster: `world.before.two = async ("machine.stop", arguments) => ...`
  const watched = (host, name, part) => new Proxy(part, { get: (_, key) => typeof part[key] !== "function" ? part[key] : async (...args) => { await world.before[host]?.(`${name}.${key}`, args); const got = await part[key](...args); await world.after[host]?.(`${name}.${key}`, args, got); return got; } });
  const seenFrom = (host) => over(client, Object.fromEntries(Object.entries({
    node: { list: async () => ["one", "two", "three"].map((name) => ({ name, kind: "worker", health: world.dead.has(name) ? "dead" : "alive" })) },
    point: over(client.point, {}), disk: over(client.disk, {}),
    machine: over(client.machine, {
      list: async () => { await late(); const all = (await client.machine.list()).map(seen); await late(); return all; }, get: async (id) => seen(await client.machine.get(id)),
      create: async ({ on, ...rest }) => { if (HEIRS.test(rest.name)) world.tried = (world.tried ?? 0) + 1; await late(); const machine = await client.machine.create(rest); world.on.set(machine.id, on); return seen(machine); },
      net: (id, name) => client.machine.net(id, name), stop: (id, options) => client.machine.stop(id, options), remove: (id, options) => client.machine.remove(id, options),
      fs: { readText: async (id) => { const boot = world.boots.has(id) ? world.boots.get(id) : "first"; if (!boot) throw new Error("unreachable"); return `${boot}\n`; } }, device: client.machine.device,
    }),
  }).map(([name, part]) => [name, watched(host, name, part)])));
  world.start = async (host) => { // or again: a service that began anew knows nothing of before
    let caller;
    const server = serve({ control: seenFrom(host), listen: "127.0.0.1", port: 0, host, log: (line) => world.lines.push(JSON.parse(line)), runtime: { whoIs: async () => caller }, sweepEvery: 50, turnsEvery: 150, silentFor: 200, endedFor: 200, forgetAfter: 300, ...options });
    server.unref(); await once(server, "listening"); world.servers.push(server);
    let last = Promise.resolve(); // whoIs answers for the request that is under way
    world.asks[host] = (machine, path) => (last = last.then(async () => { caller = seen(machine); return (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text(); }));
  };
  for (const host of ["one", "two", "three"]) await world.start(host);
  world.ask = (machine, path) => world.asks[world.on.get(machine.id)](machine, path);
  world.named = async (what) => (await client.machine.list()).filter((machine) => what.test(machine.name)).sort((a, b) => (a.id < b.id ? -1 : 1));
  world.wait = async (what, when) => { for (let k = 0; k < 400; k++) { const got = await when(); if (got) return got; await new Promise((r) => setTimeout(r, 10)); } assert.fail(`never ${what}: ${JSON.stringify(world.lines)}`); };
  world.orphans = async (original, times = 1) => { // its copies off its worker ask, as often as they do
    for (let k = 0; k < times; k++) { for (const copy of await world.named(new RegExp(`-of-${original.id}(-at-|$)`))) if (/-copy-/.test(copy.name) && !world.dead.has(world.on.get(copy.id))) await world.ask(copy, `/heir?round=7&copies=${wanted}&boot=first`); await new Promise((r) => setTimeout(r, 30)); }
  };
  world.copiesOf = (original) => world.wait("its copies", async () => { const all = await world.named(new RegExp(`-copy-.*-of-${original.id}(-at-|$)`)); return all.length === wanted && all; });
  world.close = async () => { for (const server of world.servers) server.close(); await client.close(); await cluster.close(); };
  await world.ask(made, `/fork?round=7&copies=${wanted}`);
  await world.wait("forked", async () => (await world.ask(made, "/role?round=7")) === "original");
  await world.copiesOf(made);
  return Object.assign(world, { original: made });
}

for (const how of ["dies", "loses its power and is back", "is back, but the machine there answers nobody"]) test(`the worker of an original ${how}: one new original goes on from the point, with copies that know where it is`, async () => {
  const world = await orphaned({ copies: 3 }), { original, client } = world, before = await world.copiesOf(original);
  await world.orphans(original, 10); // its machine answers, and is the same: it is only not reached
  assert.equal((await world.named(HEIRS)).length, 0);
  assert.ok(before.length);
  await world.close();
  const other = await orphaned({ copies: 3 });
  if (how === "dies") other.dead.add("one"); else other.boots.set(other.original.id, how.includes("nobody") ? "" : "second");
  await other.orphans(other.original, 1);
  if (how.includes("nobody")) assert.equal((await other.named(HEIRS)).length, 0); // it may still be starting
  const [heir] = await other.wait("an heir", async () => { await other.orphans(other.original); const all = await other.named(HEIRS); return all.length && all; });
  await other.wait("its round", async () => (await other.ask(heir, "/role?round=7")) === "original");
  assert.equal(await other.ask(heir, "/fork?round=7&copies=3"), "yes");
  const own = await other.copiesOf(heir), address = (await other.client.machine.net(heir.id, "eth0")).ip;
  assert.match(await other.ask(own[0], "/role?round=7"), new RegExp(`^copy \\d ${own[0].id}@\\w+ ${address.replaceAll(".", "\\.")}$`));
  await other.wait("the old copies gone", async () => !(await other.named(new RegExp(`-of-${other.original.id}$`))).some((machine) => /-copy-/.test(machine.name)));
  await other.wait("the old original stopped", async () => (await other.client.machine.get(other.original.id)).phase === "stopped"); // and kept: it is the user's
  assert.equal((await other.named(HEIRS)).length, 1);
  assert.equal((await other.client.point.list()).length, 1);
  await other.close();
});
for (const [what, as] of [["ended, and its machine with it", { phase: "stopped", wanted: "stopped" }], ["is paused by somebody", { phase: "paused", wanted: "paused" }], ["is being moved", { moving: "two" }]]) test(`an original that ${what} is not made again`, async () => {
  const world = await orphaned();
  world.boots.set(world.original.id, ""); world.as.set(world.original.id, as); // such a machine answers nobody
  await world.orphans(world.original, 25);
  assert.equal((await world.named(HEIRS)).length, 0);
  const left = (await world.named(/-copy-/)).length;
  assert.ok(as.wanted === "stopped" ? left === 0 : left === 2, `${left} copies`); // copies of what has ended are cleared away, others wait
  await world.close();
});
test("services that all act at the same moment leave one new original", async () => {
  for (let k = 0; k < 5; k++) {
    const world = await orphaned({ copies: 3 });
    world.dead.add("one");
    await new Promise((r) => setTimeout(r, 5));
    await world.orphans(world.original); await new Promise((r) => setTimeout(r, 350)); // each has waited for its turn by now
    await Promise.all((await world.named(/-copy-/)).filter((copy) => copy.name.endsWith(world.original.id)).filter((copy) => world.on.get(copy.id) !== "one").map((copy) => world.ask(copy, "/heir?round=7&copies=3&boot=first")));
    await world.wait("one that goes on", async () => { await world.orphans(world.original); return world.lines.some((line) => line.heir); });
    await new Promise((r) => setTimeout(r, 200));
    assert.equal((await world.named(HEIRS)).length, 1); assert.equal(world.lines.filter((line) => line.heir).length, 1);
    await world.close();
  }
});
test("a new original whose worker dies too is followed by another, and the point stays until the last is done", async () => {
  const world = await orphaned({ copies: 3 });
  let now = world.original;
  for (const [nth, worker] of [[1, "one"], [2, undefined]]) {
    const lost = worker ?? world.on.get(now.id);
    world.dead.clear(); world.dead.add(lost);
    const next = await world.wait(`heir ${nth}`, async () => { await world.orphans(now); return (await world.named(new RegExp(`-heir-${nth}-of-${world.original.id}$`)))[0]; });
    await world.wait("its round", async () => (await world.ask(next, "/role?round=7")) === "original");
    await world.copiesOf(next); assert.notEqual(world.on.get(next.id), lost);
    now = next;
  }
  assert.equal((await world.client.point.list()).length, 1);
  await world.close();
});
test("a new original whose service has forgotten it goes on alone, once the old one is stopped", async () => {
  const world = await orphaned(), { original, client } = world;
  const point = (await client.point.list())[0], disk = await client.disk.copy(point.disks.boot, {}, { wait: true });
  const heir = await client.machine.create({ name: `round-7-heir-1-of-${original.id}`, from: { kind: point.kind, point: point.id, disk: disk.id }, devices: [client.machine.device.net({ name: "eth0", network: world.network })] });
  world.on.set(heir.id, "two");
  assert.equal(await world.ask(heir, "/role?round=7"), "wait");
  await world.wait("told to go on alone", async () => (await world.ask(heir, "/role?round=7")) === "failed");
  assert.equal((await client.machine.get(original.id)).phase, "stopped");
  await world.close();
});
test("services that decide at the same moment, on a slow cluster, do not get in each other's way for ever", async () => {
  for (const how of ["dead", "silent"]) for (let k = 0; k < 3; k++) {
    const world = await orphaned({ copies: 5, slow: 25 });
    if (how === "dead") world.dead.add("one"); else world.boots.set(world.original.id, "");
    const asking = (async () => { while (!world.over) { await Promise.all((await world.named(/-copy-/)).filter((copy) => copy.name.endsWith(world.original.id) && world.on.get(copy.id) !== "one").map((copy) => world.ask(copy, "/heir?round=7&copies=5&boot=first"))); await new Promise((r) => setTimeout(r, 20)); } })();
    await world.wait("one that goes on", async () => world.lines.some((line) => line.heir));
    await new Promise((r) => setTimeout(r, 400)); world.over = true; await asking;
    assert.equal(world.tried, 1, `${world.tried} were made, to keep one`);
    assert.equal(world.lines.filter((line) => line.heir).length, 1);
    await world.wait("only one", async () => (await world.named(HEIRS)).length === 1);
    await world.close();
  }
});

// What a reader who had not written it found in the first version
const nap = (ms) => new Promise((r) => setTimeout(r, ms)), never = new Promise(() => {});
const role = (w, m) => w.ask(m, "/role?round=7");
const state = async (w) => (await w.client.machine.list()).map((m) => `${m.name} on ${w.on.get(m.id)} ${m.phase}/${m.wanted}`).join("; ");
const goes = async (w, heirs, ms = 1500) => { const went = new Set(); for (const end = Date.now() + ms; Date.now() < end; await nap(20)) for (const h of await w.named(HEIRS)) if (h.phase === "running" && ["original", "failed"].includes(await role(w, h))) went.add(h.id); return [...went]; };
for (const [call, nth] of [["machine.list", 2], ["machine.net", 2], ["machine.stop", 0]]) test(`one failed ${call} after the heir is made: the program still goes on`, async () => {
  const w = await orphaned({ copies: 3 }); let made = false, failed = false;
  w.after.two = w.after.three = async (c) => { if (c === "machine.create") made = true; };
  w.before.two = w.before.three = async (c) => { if (made && !failed && c === call) { failed = true; throw new Error("no leader"); } };
  w.dead.add("one"); await w.orphans(w.original, 20); assert.ok(failed || call === "machine.stop");
  const went = await goes(w); await w.orphans(w.original, 10);
  assert.equal((await goes(w, 0, 300)).length, 1, (await state(w)) + JSON.stringify(w.lines)); await w.close();
});
test("node.list fails after the round is written: the old machine is still stopped", async () => {
  const w = await orphaned({ copies: 3 }); let made = false, failed = false;
  w.after.two = w.after.three = async (c) => { if (c === "machine.create") made = true; };
  w.before.two = w.before.three = async (c) => { if (made && !failed && c === "node.list") { failed = true; throw new Error("no leader"); } };
  w.dead.add("one"); await w.orphans(w.original, 20); assert.ok(failed);
  const went = await goes(w); w.dead.clear(); await w.orphans(w.original, 20);
  assert.equal(went.length, 1); assert.equal((await w.client.machine.get(w.original.id)).wanted, "stopped", (await state(w)) + JSON.stringify(w.lines)); await w.close();
});
test("two heirs made, the second's service restarts before it clears it: one goes on", async () => {
  const w = await orphaned({ copies: 3 }); let hold, held = new Promise((r) => (hold = r)), waiting = false, crash = false;
  // three has read the machines before two made its heir, and is slow to copy the disk; it dies right after its create
  w.before.three = async (c) => { if (crash) await never; if (c === "disk.copy") { waiting = true; await held; } };
  w.after.three = async (c) => { if (c === "machine.create") { crash = true; await never; } };
  w.before.two = async (c) => { if (c === "point.list" && !waiting) await w.wait("three waits", () => waiting); };
  w.dead.add("one");
  const cs = (await w.copiesOf(w.original)).filter((c) => w.on.get(c.id) !== "one");
  const three = cs.find((c) => w.on.get(c.id) === "three"), two = cs.find((c) => w.on.get(c.id) === "two");
  for (const c of [three, two]) await w.ask(c, "/heir?round=7&copies=3&boot=first"); await nap(200);
  for (const c of [three]) await w.ask(c, "/heir?round=7&copies=3&boot=first"); // its turn has come
  await w.wait("three waits", () => waiting); await w.ask(two, "/heir?round=7&copies=3&boot=first");
  await w.wait("two's goes on", () => w.lines.some((l) => l.heir)); hold(); await w.wait("crash", () => crash);
  w.before.three = w.after.three = undefined; await w.start("three");
  const went = await goes(w); assert.equal(went.length, 1, (await state(w)) + JSON.stringify(w.lines)); await w.close();
});
test("its user stops it while the heir is being made: it stays stopped", async () => {
  const w = await orphaned({ copies: 3 }); let did = false;
  w.boots.set(w.original.id, "second");
  w.before.two = w.before.three = async (c) => { if (c === "disk.copy" && !did) { did = true; await w.client.machine.stop(w.original.id, { force: true, wait: true }); } };
  await w.orphans(w.original, 20); assert.ok(did); assert.equal((await goes(w)).length, 0, await state(w)); await w.close();
});
test("a program that ended, seen as ended, and then its worker dies: stays ended", async () => {
  const w = await orphaned({ copies: 3 }); await w.orphans(w.original, 2); w.dead.add("one"); await w.orphans(w.original, 20);
  assert.equal((await goes(w)).length, 0, await state(w)); await w.close();
});
for (const p of ["paused", "hibernated"]) test(`${p} by its user, seen so, then its worker dies: not brought back`, async () => {
  const w = await orphaned({ copies: 3 }); w.as.set(w.original.id, { phase: p, wanted: p }); await w.orphans(w.original, 5); w.dead.add("one"); await w.orphans(w.original, 20);
  assert.equal((await goes(w)).length, 0, await state(w)); await w.close();
});
test("out of reach for a moment twice, long apart: living copies stay", async () => {
  const w = await orphaned({ copies: 3 }); await w.orphans(w.original, 1); await nap(400); assert.equal((await w.copiesOf(w.original)).length, 3); await w.orphans(w.original, 1); await nap(200);
  assert.equal((await w.named(/-copy-/)).length, 3, await state(w)); await w.close();
});
test("a stranger's machine, by its name alone, stops nobody", async () => {
  const w = await orphaned(), victim = w.original;
  const s = await w.client.machine.create({ name: `round-5-heir-1-of-${victim.id}`, from: await w.client.image.oci("docker.io/library/busybox:1.37"), devices: [] }); w.on.set(s.id, "three");
  await w.ask(s, "/role?round=5"); await w.ask(s, "/role?round=5");
  assert.equal((await w.client.machine.get(victim.id)).phase, "running", await state(w)); await w.close();
});
test("the heir's worker dies before its copies are there: another follows", async () => {
  const w = await orphaned({ copies: 3 }); let first = false;
  w.before.two = async (c, [a]) => { if (c === "machine.create" && /-copy-/.test(a.name)) await never; };
  w.dead.add("one"); const three = (await w.copiesOf(w.original)).find((c) => w.on.get(c.id) === "two");
  await w.wait("heir", async () => { await w.ask(three, "/heir?round=7&copies=3&boot=first"); return w.lines.some((l) => l.heir); });
  const h = (await w.named(HEIRS))[0]; assert.equal(w.on.get(h.id), "two"); await nap(300);
  w.dead.add("two"); for (let k = 0; k < 20; k++) { await w.orphans(w.original); await w.orphans(h); }
  assert.ok((await w.named(/-heir-2-/)).length, await state(w)); await w.close();
});
test("a copy that could not be stopped at its first /alone is cleared at a later one", async () => {
  const w = await orphaned({ copies: 2 }); let failed = 0; w.before.three = async (n) => { if (n === "machine.stop" && !failed++) throw new Error("slow"); };
  const c = (await w.copiesOf(w.original)).find((c) => w.on.get(c.id) === "three");
  for (let k = 0; k < 20; k++) { await w.ask(c, "/alone?round=7"); await nap(20); }
  assert.ok(!(await w.named(/-copy-/)).some((m) => m.id === c.id), await state(w)); await w.close();
});
test("the heir rests stopped (its start called off) on a living worker: another follows", async () => {
  const w = await orphaned({ copies: 3 }); 
  w.after.two = w.after.three = async (c, a, r) => { if (c === "machine.create" && /-heir-1-/.test(r.name)) { w.as.set(r.id, { phase: "stopped", wanted: "stopped", calledOff: { doing: "start", why: "x" } }); } };
  w.dead.add("one"); for (let k = 0; k < 30; k++) { await w.orphans(w.original); for (const h of await w.named(HEIRS)) await w.orphans(h); }
  assert.ok((await goes(w)).filter((id) => !w.as.has(id)).length, `${await state(w)} ${JSON.stringify(w.lines)}`); await w.close();
});
test("a create whose answer is lost, and a second heir: one goes on", async () => {
  const w = await orphaned({ copies: 3 }); let hold, held = new Promise((r) => (hold = r)), waiting = false, lost = false;
  w.before.three = async (c) => { if (c === "disk.copy" && !waiting) { waiting = true; await held; } };
  w.after.three = async (c) => { if (c === "machine.create" && !lost) { lost = true; throw new Error("deadline"); } };
  w.dead.add("one"); const cs = (await w.copiesOf(w.original)), three = cs.find((c) => w.on.get(c.id) === "three"), two = cs.find((c) => w.on.get(c.id) === "two");
  for (let k = 0; k < 20; k++) { await w.ask(three, "/heir?round=7&copies=3&boot=first"); await nap(20); }
  for (let k = 0; k < 20; k++) { await w.ask(two, "/heir?round=7&copies=3&boot=first"); await nap(20); }
  await w.wait("one goes on", () => w.lines.some((l) => l.heir)); hold(); await w.wait("lost", () => lost); await nap(50);
  assert.equal((await goes(w)).length, 1, (await state(w)) + JSON.stringify(w.lines)); await w.close();
});
test("the heir has the egress and names of the original's net", async () => {
  const w = await orphaned({ copies: 3, net: { egress: false, names: ["db"] } }); w.dead.add("one"); await w.orphans(w.original, 20);
  const h = (await w.named(HEIRS))[0], a = await w.client.machine.net(w.original.id, "eth0"), b = await w.client.machine.net(h.id, "eth0");
  assert.deepEqual([b.egress, b.names], [a.egress, a.names]); await w.close();
});
test("a heir that goes on alone and is stopped by its user leaves no point", async () => {
  const w = await orphaned({ copies: 3 }); let crash = false;
  w.after.two = async (c) => { if (c === "machine.create") { crash = true; await never; } }; w.before.two = async () => { if (crash) await never; };
  w.dead.add("one"); const c = (await w.copiesOf(w.original)).find((c) => w.on.get(c.id) === "two"); await w.wait("crash", async () => { await w.ask(c, "/heir?round=7&copies=3&boot=first"); return crash; });
  w.before.two = w.after.two = undefined; await w.start("two"); const went = await goes(w, 0, 400); assert.equal(went.length, 1);
  await w.client.machine.stop(went[0], { force: true, wait: true }); w.dead.clear();
  await w.orphans(w.original, 10); for (const c of await w.named(/-copy-/)) await w.ask(c, "/alone?round=7"); await nap(300);
  assert.equal((await w.client.point.list()).length, 0, await state(w)); await w.close();
});
test("the stop of an old one that fails at once is not asked without pause", async () => {
  const w = await orphaned({ copies: 3 }); let n = 0; w.boots.set(w.original.id, "second");
  w.before.two = w.before.three = async (c) => { if (c === "machine.stop") { n++; if (n < 5000) throw new Error("no leader"); } };
  for (let k = 0; k < 30 && !n; k++) await w.orphans(w.original); const a = n; await nap(500); assert.ok(n < 20, `${n}`); await w.close();
});

// Between two regions
const region = async (w, original, number, { watch = 1, copies: wanted = 3, end = true } = {}) => { // one region of the original, to its end unless told otherwise
  await w.ask(original, `/fork?round=${number}&copies=${wanted}`);
  await w.wait(`round ${number} forked`, async () => (await w.ask(original, `/role?round=${number}`)) === "original");
  const copies = await w.wait("its copies", async () => { const all = await w.named(new RegExp(`^round-${number}-copy-.*-of-${original.id}(-at-|$)`)); return all.length === wanted && all; });
  if (!end) return copies;
  const said = []; for (const copy of copies) { const [, nth, who] = (await w.ask(copy, `/role?round=${number}`)).split(" "); said.push(`${nth}_${who}_aa_7_5_6`); }
  await w.ask(original, `/done?round=${number}&secret=aa&pid=7&returned=4&back=5&merged=6&wrong=0&watch=${watch}&copies=${said.join(",")}`);
  await w.wait(`round ${number} cleared`, async () => (await w.ask(original, `/cleared?round=${number}`)) === "yes");
  return copies;
};
const asks = async (w, original, times = 1) => { // every copy that lives off its original's worker, of whatever region
  for (let k = 0; k < times; k++) { for (const copy of await w.named(new RegExp(`-copy-.*-of-${original.id}(-at-|$)`))) if (!w.dead.has(w.on.get(copy.id)) && w.on.get(copy.id) !== w.on.get(original.id)) await w.ask(copy, `/heir?round=${/^round-(\d+)/.exec(copy.name)[1]}&copies=3&boot=first`); await nap(25); }
};
const points = async (w) => (await w.client.point.list()).map((point) => point.name).sort();
const start = () => orphaned({ copies: 3 }); // which has begun round 7

test("between two regions one copy on another worker stays, and with it the program outlives its server", async () => {
  const w = await start(); await region(w, w.original, 7);
  const [watch, ...more] = await w.named(/-copy-/); assert.equal(more.length, 0); assert.notEqual(w.on.get(watch.id), "one"); assert.deepEqual(await points(w), ["round 7"]);
  w.dead.add("one");
  const heir = await w.wait("an heir", async () => { await asks(w, w.original); return (await w.named(HEIRS))[0]; });
  await w.wait("its round", async () => (await role(w, heir)) === "original"); await w.copiesOf(heir);
  await w.wait("the watch relieved", async () => !(await w.named(new RegExp(`-copy-.*-of-${w.original.id}$`))).length);
  assert.equal(w.lines.filter((line) => line.heir).length, 1); await w.close();
});
test("the watch stays for some regions, then a later one takes over, and nothing piles up", async () => {
  const w = await start(); await region(w, w.original, 7); const watched = [];
  for (let number = 8; number < 34; number++) { await region(w, w.original, number); const copies = await w.named(/-copy-/), at = await points(w); assert.equal(copies.length, 1); assert.equal(at.length, 1); assert.equal(copies[0].name.split("-")[1], at[0].split(" ")[1]); watched.push(Number(at[0].split(" ")[1])); }
  assert.deepEqual([...new Set(watched)], [7, 15, 23, 31]); await w.close();
});
test("in long regions the watch changes with the time", async () => {
  const w = await orphaned({ copies: 3, options: { watchFor: 1 } }); await region(w, w.original, 7);
  for (const number of [8, 9, 10]) { await region(w, w.original, number); assert.deepEqual(await points(w), [`round ${number}`]); } await w.close();
});
test("the server dies long after the watch's region: the program goes on from there", async () => {
  const w = await start(); for (let number = 7; number < 12; number++) await region(w, w.original, number);
  w.dead.add("one"); const heir = await w.wait("an heir", async () => { await asks(w, w.original); return (await w.named(HEIRS))[0]; });
  assert.match(heir.name, /^round-7-/); await w.wait("its round", async () => (await role(w, heir)) === "original"); assert.equal((await w.named(HEIRS)).length, 1); await w.close();
});
test("without the wish for an heir nothing stays", async () => {
  const w = await start(); await region(w, w.original, 7, { watch: 0 });
  assert.equal((await w.named(/-copy-/)).length, 0); assert.equal((await points(w)).length, 0); await w.close();
});
test("the server dies in a region, with the watch of the one before still there: only the later region goes on", async () => {
  for (let k = 0; k < 3; k++) {
    const w = await start(); await region(w, w.original, 7); await region(w, w.original, 8, { end: false });
    assert.equal((await w.named(/-copy-/)).length, 4); w.dead.add("one");
    const heir = await w.wait("an heir", async () => { await asks(w, w.original); return (await w.named(HEIRS))[0]; });
    assert.match(heir.name, /^round-8-/);
    await w.wait("its round", async () => (await w.ask(heir, "/role?round=8")) === "original"); await asks(w, w.original, 15);
    assert.equal((await w.named(HEIRS)).length, 1); assert.deepEqual((await points(w)), ["round 8"]); assert.equal((await w.named(/^round-7-/)).length, 0);
    await w.close();
  }
});
test("a region that was refused leaves the watch of the one before", async () => {
  const w = await start(); await region(w, w.original, 7); await region(w, w.original, 8, { watch: 0 });
  assert.deepEqual(await points(w), ["round 7"]); assert.match((await w.named(/-copy-/))[0].name, /^round-7-/); await w.close();
});
test("the program ends: its watch goes too", async () => {
  const w = await start(); await region(w, w.original, 7); // its machine still answers, and is the same
  await w.wait("nothing left", async () => { await asks(w, w.original); return !(await w.named(/-copy-/)).length && !(await points(w)).length; });
  assert.equal((await w.named(HEIRS)).length, 0); await w.close();
});
test("only once in many changes does the watch go before the next is there, for virtax to merge what lies under it", async () => {
  const w = await orphaned({ copies: 3, options: { watchFor: 1, changesMost: 4 } }); let none = 0, all = 0; await region(w, w.original, 7);
  w.before.one = async (call) => { if (call === "machine.capture") { all++; if (!(await w.client.point.list()).length && !(await w.named(/-copy-/)).length) none++; } };
  for (let number = 8; number < 24; number++) await region(w, w.original, number);
  assert.equal(all, 16); assert.equal(none, 4); await w.close();
});
