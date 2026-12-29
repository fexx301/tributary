// The service against the SDK's own fake control plane: the calls are right and the pass rule can fail.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer } from "node:net";
import { afterEach, test } from "node:test";
import { connect } from "virtax";
import { control as fake } from "virtax/testing";
import { serve } from "./service.mjs";

const open = []; // a check that fails must not leave a cluster behind, which would keep this process alive
const control = async (options) => { const cluster = await fake(options); open.push(cluster); return cluster; };
afterEach(async () => { for (const cluster of open.splice(0)) await Promise.race([cluster.close(), new Promise((r) => setTimeout(r, 1000).unref())]).catch(() => {}); });

async function round({ spoil = {} } = {}) {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({
    name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"),
    devices: [client.machine.device.net({ name: "eth0", network })],
  });
  const disks = (await client.disk.list()).length;
  let caller = original;
  const lines = [];
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, host: "here", log: (line) => lines.push(JSON.parse(line)), runtime: { whoIs: async () => caller } });
  server.unref();
  await once(server, "listening");
  const ask = async (as, path) => { caller = as; return (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text(); };
  const until = async (as, path, want) => { for (let i = 0; i < 500; i++) { if ((await ask(as, path)) === want) return; await new Promise((r) => setTimeout(r, 10)); } assert.fail(`${path}: never ${want}; ${JSON.stringify(lines)}`); };
  assert.equal(await ask(original, "/soon"), "no");
  await until(original, "/soon", "yes");
  assert.equal((await client.point.list()).length, 0); // taken once, and given up
  await ask(original, "/fork?round=0&copies=3");
  await ask(original, "/fork?round=0&copies=3");
  await until(original, "/role?round=0", "original");
  const copies = async (n) => { let all = []; for (let i = 0; i < 300 && all.length < n; i++) { all = (await client.machine.list()).filter((m) => m.id !== original.id); await new Promise((r) => setTimeout(r, 10)); } assert.equal(all.length, n, JSON.stringify(lines)); return all; };
  const machines = await copies(3);
  assert.equal(await ask(machines[0], "/fork?round=0&copies=3"), "yes"); // one that woke in the original's request
  assert.equal(await ask(machines[0], "/fork?round=1&copies=3"), "a copy forks nothing");
  if (spoil.lose) { // copy 1 is lost: another takes its number, on another worker, once however often it is asked for
    await ask(original, "/again?round=0&number=1&try=1");
    await ask(original, "/again?round=0&number=1&try=1");
    const more = await copies(4);
    const late = machines.findIndex((m) => m.name.startsWith("round-0-copy-1-of"));
    machines[late] = more.find((m) => m.name.startsWith("round-0-copy-1-try-1-of"));
  }
  if (spoil.late) await ask(original, "/again?round=0&number=1&try=1"); // and the first one answers after all, before the second is made
  const said = [];
  for (const machine of machines) {
    const [, number, who] = (await ask(machine, "/role?round=0")).split(" ");
    const where = machine.on === original.on ? "here" : "elsewhere";
    said.push(`${number}_${who.replace("here", number === "1" && spoil.host ? (where === "here" ? "elsewhere" : "here") : where)}_${number === "1" && spoil.secret ? "bb" : "aa"}_7_5_6`);
  }
  await ask(original, `/done?round=0&secret=aa&pid=7&returned=4&copies=${said.join(",")}&back=5&merged=6&wrong=${spoil.wrong ?? 0}`);
  await until(original, "/cleared?round=0", "yes");
  await ask(original, "/again?round=0&number=1&try=2"); // too late: nothing is made any more
  await new Promise((r) => setTimeout(r, 50));
  assert.equal((await client.machine.list()).length, 1); // the lost one too
  assert.equal((await client.disk.list()).length, disks);
  server.close(); await client.close(); await cluster.close();
  return lines;
}

test("a fork is made once, numbered, checked and cleared", async () => {
  const lines = await round();
  assert.equal(lines.filter((line) => line.early).length, 1);
  assert.equal(lines.find((line) => "right" in line).right, true, JSON.stringify(lines));
});
test("a lost copy is started again, once, and its answer counts", async () => {
  const lines = await round({ spoil: { lose: true } });
  assert.equal(lines.filter((line) => line.again === 1).length, 1);
  assert.equal(lines.find((line) => "right" in line).right, true, JSON.stringify(lines));
});
test("a copy whose original is gone, and a round from before the service started, are swept away", async () => {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const start = async () => {
    const at = { caller: original }; at.server = serve({ control: client, listen: "127.0.0.1", port: 0, log: () => {}, runtime: { whoIs: async () => at.caller } });
    at.server.unref(); await once(at.server, "listening");
    at.ask = async (as, path) => { at.caller = as; return (await fetch(`http://127.0.0.1:${at.server.address().port}${path}`)).text(); };
    return at;
  };
  const count = async (machines, points) => { let now; for (let i = 0; i < 300; i++) { now = [(await client.machine.list()).length, (await client.point.list()).length]; if (now[0] === machines && now[1] === points) return; await new Promise((r) => setTimeout(r, 10)); } assert.deepEqual(now, [machines, points]); };
  const first = await start();
  await first.ask(original, "/fork?round=1&copies=2"); await count(3, 1);
  await first.ask(original, "/fork?round=2&copies=2"); await count(5, 2);
  const [one, two] = (await client.machine.list()).filter((m) => m.name.startsWith("round-1-"));
  assert.equal(await first.ask(one, "/alone?round=2"), "a copy forks nothing"); // only itself, by its own round
  assert.equal(await first.ask(one, "/alone?round=1"), "yes"); await count(4, 2);
  await first.ask(two, "/alone?round=1"); await count(3, 1); // the last one takes the point along
  const second = await start(); // knows of no round
  assert.equal(await second.ask(original, "/done?round=2&copies="), "failed"); await count(1, 0);
  first.server.close(); second.server.close(); await client.close(); await cluster.close();
});
test("rounds in quick turn leave virtax moments at which nothing is left of any, to merge the layers of memory", async () => {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const left = []; // machines and points besides the original, as each point is asked for
  const machine = new Proxy(client.machine, { get: (of, name) => name === "capture" ? async (...given) => { left.push((await client.machine.list()).length - 1 + (await client.point.list()).length); return of.capture(...given); } : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const seen = new Proxy(client, { get: (of, name) => name === "machine" ? machine : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const server = serve({ control: seen, listen: "127.0.0.1", port: 0, log: () => {}, runtime: { whoIs: async () => original } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  for (let round = 0; round < 24; round++) {
    await ask(`/fork?round=${round}&copies=2`);
    let role; for (let i = 0; i < 1000 && (role = await ask(`/role?round=${round}`)) === "wait"; i++) await new Promise((r) => setTimeout(r, 2));
    assert.equal(role, "original");
    await ask(`/done?round=${round}&copies=`); // and on at once
  }
  assert.equal(left.length, 24);
  for (let at = 0; at + 8 <= 24; at++) assert(left.slice(at, at + 8).includes(0), `none of 8 rounds from ${at}: ${left}`);
  server.close(); await client.close(); await cluster.close();
});
test("a machine that virtax takes no more points of is told so soon, and is let be for a while", async () => {
  let asked = 0; const removed = [];
  const never = (thing, { signal }) => new Promise((_, no) => signal.addEventListener("abort", () => no(signal.reason)));
  const client = {
    node: { list: async () => [{ kind: "worker", name: "w" }] }, waitForReady: never, disk: { get: async () => ({}) }, point: { remove: async ({ id }) => removed.push(id) },
    machine: { net: async () => ({ network: "n" }), get: async () => ({ on: "w", waiting: "its memory on this worker has 64 layers, as many as a region may have, and cannot be frozen once more" }), capture: async () => ({ id: `pnt_${++asked}`, kind: "oci", disks: { boot: "d" } }) },
  };
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, log: () => {}, watchEvery: 10, runtime: { whoIs: async () => ({ id: "mch_a", name: "a" }) } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  for (const round of [1, 2]) {
    await ask(`/fork?round=${round}&copies=2`);
    let role; for (let i = 0; i < 200 && (role = await ask(`/role?round=${round}`)) === "wait"; i++) await new Promise((r) => setTimeout(r, 10));
    assert.equal(role, "failed"); await ask(`/done?round=${round}&copies=`);
  }
  for (let i = 0; i < 100 && !removed.length; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal(asked, 1); assert.deepEqual(removed, ["pnt_1"]);
  server.close();
});
test("a copy that cannot be stopped at first is swept away later, and a machine is forked only so often", async () => {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  let refuse = 1; const lines = [];
  const machine = new Proxy(client.machine, { get: (of, name) => name === "stop" ? async (...given) => { if (refuse-- > 0) throw new Error("the worker is slow"); return of.stop(...given); } : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const slow = new Proxy(client, { get: (of, name) => name === "machine" ? machine : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const server = serve({ control: slow, listen: "127.0.0.1", port: 0, log: (line) => lines.push(JSON.parse(line)), sweepEvery: 50, most: 1, runtime: { whoIs: async () => original } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  const role = async (round) => { let role; for (let i = 0; i < 500 && (role = await ask(`/role?round=${round}`)) === "wait"; i++) await new Promise((r) => setTimeout(r, 5)); return role; };
  await ask("/fork?round=0&copies=2"); assert.equal(await role(0), "original");
  for (let i = 0; i < 300 && (await client.machine.list()).length < 3; i++) await new Promise((r) => setTimeout(r, 10));
  await ask("/done?round=0&copies=");
  for (let i = 0; i < 300 && (await client.machine.list()).length > 1; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal((await client.machine.list()).length, 1); assert.equal((await client.point.list()).length, 0);
  assert.equal(lines.find((line) => line.left).why, "the worker is slow");
  await ask("/fork?round=1&copies=2"); assert.equal(await role(1), "failed");
  server.close(); await client.close(); await cluster.close();
});
test("a machine that asks for ever more regions at once gets four, and one more when their copies are gone", async () => {
  const cluster = await control({}), client = await connect({ endpoint: "api.virtax.example", apiKey: "k" }), network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, log: () => {}, runtime: { whoIs: async () => original } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  const role = async (round) => { let role; for (let i = 0; i < 500 && (role = await ask(`/role?round=${round}`)) === "wait"; i++) await new Promise((r) => setTimeout(r, 5)); return role; };
  const copies = async () => (await client.machine.list()).filter(({ id }) => id !== original.id);
  for (let round = 0; round < 12; round++) await ask(`/fork?round=${round}&copies=2`);
  assert.deepEqual(await Promise.all(Array.from({ length: 12 }, (_, round) => role(round))), [...Array(4).fill("original"), ...Array(8).fill("failed")]);
  for (let i = 0; i < 300 && (await copies()).length < 8; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal((await copies()).length, 8);
  for (const { id } of await copies()) { await client.machine.stop(id, { force: true, wait: true }); await client.machine.remove(id, { disks: "all" }); } // as copies do whose program was ended
  await ask("/fork?round=20&copies=2"); assert.equal(await role(20), "original");
  server.close(); await client.close(); await cluster.close();
});
test("a copy that its worker has no room for is made on another", async () => {
  const cluster = await control({}), client = await connect({ endpoint: "api.virtax.example", apiKey: "k" }), network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const disks = (await client.disk.list()).length, full = Object.assign(new Error("no worker has room for the machine"), { failure: { class: "exhausted", code: "no-room" } });
  const machine = new Proxy(client.machine, { get: (of, name) => name === "create" ? async (given) => { if (given.on === original.on) throw full; return of.create(given); } : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const seen = new Proxy(client, { get: (of, name) => name === "machine" ? machine : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const lines = [], server = serve({ control: seen, listen: "127.0.0.1", port: 0, log: (line) => lines.push(line), runtime: { whoIs: async () => original } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  await ask("/fork?round=0&copies=2"); let role; for (let i = 0; i < 500 && (role = await ask("/role?round=0")) === "wait"; i++) await new Promise((r) => setTimeout(r, 5));
  let copies; for (let i = 0; i < 300 && (copies = (await client.machine.list()).filter(({ id }) => id !== original.id)).length < 2; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal(role, "original"); assert.deepEqual(copies.map(({ name }) => name.split("-of-")[0]).sort(), ["round-0-copy-0", "round-0-copy-1"]); assert.deepEqual(lines, []);
  assert.equal((await client.disk.list()).length, disks + 1 + 2); // the point's and one for each copy: none is left of the start that was refused
  server.close(); await client.close(); await cluster.close();
});
test("a copy is started again only so often, however often that is asked for", async () => {
  const cluster = await control({}), client = await connect({ endpoint: "api.virtax.example", apiKey: "k" }), network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, log: () => {}, runtime: { whoIs: async () => original } });
  server.unref(); await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  const copies = async (n) => { let now; for (let i = 0; i < 300 && (now = (await client.machine.list()).length - 1) < n; i++) await new Promise((r) => setTimeout(r, 10)); return now; };
  await ask("/fork?round=0&copies=2"); assert.equal(await copies(2), 2);
  const said = await Promise.all(Array.from({ length: 40 }, (_, tried) => ask(`/again?round=0&number=0&try=${tried + 1}`)));
  assert.equal(said.filter((one) => one === "yes").length, 6); // two for each copy and two more, as tributary.c asks for at most
  assert.equal(await copies(8), 8); await new Promise((r) => setTimeout(r, 100)); assert.equal(await copies(0), 8);
  server.close(); await client.close(); await cluster.close();
});
test("an early point that is refused at first is asked for again", async () => {
  let asked = 0; const lines = [];
  const client = { machine: { capture: async () => { if (++asked < 3) throw new Error("disk-not-whole"); return { id: "p" }; } }, point: { remove: async () => {} } };
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, log: (line) => lines.push(line), runtime: { whoIs: async () => ({ id: "mch_a", name: "a" }) } });
  server.unref(); await once(server, "listening");
  const soon = async () => (await fetch(`http://127.0.0.1:${server.address().port}/soon`)).text();
  for (let i = 0; i < 200 && (await soon()) !== "yes"; i++) await new Promise((r) => setTimeout(r, 10));
  assert.equal(asked, 3); assert.equal(lines.length, 1); assert.match(lines[0], /"early"/);
  server.close();
});
test("the original goes on only once its memory is surely saved: a copy is awake, or the point is ready", async () => {
  for (const wakes of [true, false]) {
    let ready, caller = { id: "mch_a", name: "original" };
    const kept = new Promise((r) => (ready = r)), nothing = async () => ({});
    const client = {
      node: { list: async () => [{ kind: "worker", name: "w" }] }, waitForReady: async (thing) => (thing.id === "pnt_1" ? kept : thing),
      machine: { net: async () => ({ network: "n" }), get: async () => ({ on: "w" }), capture: async () => ({ id: "pnt_1", kind: "oci", disks: { boot: "d" } }), create: async () => ({ id: "mch_c" }), device: { net: () => ({}) } },
      disk: { get: nothing, copy: async () => ({ id: "dsk_1" }) },
    };
    const server = serve({ control: client, listen: "127.0.0.1", port: 0, host: "here", log: () => {}, runtime: { whoIs: async () => caller } });
    server.unref(); await once(server, "listening");
    const role = async () => (await fetch(`http://127.0.0.1:${server.address().port}/role?round=0`)).text();
    await fetch(`http://127.0.0.1:${server.address().port}/fork?round=0&copies=1`);
    await new Promise((r) => setTimeout(r, 100));
    assert.equal(await role(), "wait"); // the point is taken and a copy asked for, and still
    if (wakes) { caller = { id: "mch_c", name: "round-0-copy-0-of-mch_a" }; assert.match(await role(), /^copy 0 /); caller = { id: "mch_a", name: "original" }; }
    else { ready(); await kept; await new Promise((r) => setTimeout(r, 20)); }
    assert.equal(await role(), "original");
    server.close();
  }
});
test("a copy that is started again as the region ends is cleared too", async () => {
  assert.equal((await round({ spoil: { late: true } })).find((line) => "right" in line).right, true);
});
for (const what of ["capture", "create"]) test(`a fork that fails at ${what} is told to the original, and nothing is left of it`, async () => {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({ name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"), devices: [client.machine.device.net({ name: "eth0", network })] });
  const disks = (await client.disk.list()).length;
  const machine = new Proxy(client.machine, { get: (of, name) => name === what ? async () => { throw new Error("no room"); } : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const broken = new Proxy(client, { get: (of, name) => name === "machine" ? machine : typeof of[name] === "function" ? of[name].bind(of) : of[name] });
  const server = serve({ control: broken, listen: "127.0.0.1", port: 0, log: () => {}, runtime: { whoIs: async () => original } });
  server.unref();
  await once(server, "listening");
  const ask = async (path) => (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text();
  const until = async (path, want) => { for (let i = 0; i < 500; i++) { if ((await ask(path)) === want) return; await new Promise((r) => setTimeout(r, 10)); } assert.fail(`${path}: never ${want}`); };
  assert.equal(await ask("/role?round=5"), "failed"); // a round this service knows nothing of
  await ask("/fork?round=0&copies=2");
  await until("/role?round=0", "failed");
  await ask("/done?round=0&copies=");
  await until("/cleared?round=0", "yes");
  assert.deepEqual([(await client.machine.list()).length, (await client.point.list()).length, (await client.disk.list()).length], [1, 0, disks]);
  server.close(); await client.close(); await cluster.close();
});
for (const [what, spoil] of [["lost its memory", { secret: true }], ["woke on another server than the cluster says", { host: true }], ["sent a wrong word", { wrong: 1 }]])
  test(`not right: a copy ${what}`, async () => assert.equal((await round({ spoil })).find((line) => "right" in line).right, false));
test("the worker is asked over its socket, with what the image holds", async () => {
  const at = mkdtempSync(join(tmpdir(), "tributary-"));
  try {
    mkdirSync(join(at, "files"));
    cpSync("host/service.mjs", join(at, "files/service.mjs")); cpSync("node_modules", join(at, "files/node_modules"), { recursive: true });
    writeFileSync(join(at, "config"), "null");
    const free = createServer().listen(0, "127.0.0.1"); await once(free, "listening");
    const port = free.address().port; free.close(); await once(free, "close");
    const child = spawn(process.execPath, [join(at, "files/service.mjs"), "--listen=127.0.0.1", `--config=${join(at, "config")}`, `--worker=${join(at, "none.sock")}`],
      { cwd: at, env: { VIRTAX_API: "127.0.0.1", VIRTAX_API_KEY: "k", TRIBUTARY_PORT: String(port) } });
    let said = ""; child.stdout.on("data", (d) => (said += d)); child.stderr.on("data", (d) => (said += d));
    let answer; for (let i = 0; i < 100 && !answer; i++) { answer = await fetch(`http://127.0.0.1:${port}/role?round=0`).catch(() => undefined); if (!answer) await new Promise((r) => setTimeout(r, 50)); }
    child.kill();
    assert.equal(answer?.status, 500, said); // no worker is there to answer, and that alone is what fails
    assert.doesNotMatch(said, /ENOENT[^"]*(proto|node_modules)|Cannot find/);
  } finally { rmSync(at, { recursive: true }); }
});
