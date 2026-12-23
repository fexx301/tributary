// The service against the SDK's own fake control plane: the calls are right and the pass rule can fail.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { connect } from "virtax";
import { control } from "virtax/testing";
import { serve } from "./service.mjs";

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
test("the original goes on only once its memory is surely saved: a copy is awake, or the point is ready", async () => {
  for (const wakes of [true, false]) {
    let ready, caller = { id: "mch_a", name: "original" };
    const kept = new Promise((r) => (ready = r)), nothing = async () => ({});
    const client = {
      node: { list: async () => [{ kind: "worker", name: "w" }] }, waitForReady: (thing) => (thing.id === "pnt_1" ? kept : thing),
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
    const child = spawn(process.execPath, [join(at, "files/service.mjs"), "--listen=127.0.0.1", `--config=${join(at, "config")}`, `--worker=${join(at, "none.sock")}`],
      { cwd: at, env: { VIRTAX_API: "127.0.0.1", VIRTAX_API_KEY: "k", TRIBUTARY_PORT: "18080" } });
    let said = ""; child.stdout.on("data", (d) => (said += d)); child.stderr.on("data", (d) => (said += d));
    let answer; for (let i = 0; i < 100 && !answer; i++) { answer = await fetch("http://127.0.0.1:18080/role?round=0").catch(() => undefined); if (!answer) await new Promise((r) => setTimeout(r, 50)); }
    child.kill();
    assert.equal(answer?.status, 500, said); // no worker is there to answer, and that alone is what fails
    assert.doesNotMatch(said, /ENOENT[^"]*(proto|node_modules)|Cannot find/);
  } finally { rmSync(at, { recursive: true }); }
});
