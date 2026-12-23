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
  let caller = original;
  const lines = [];
  const server = serve({ control: client, listen: "127.0.0.1", port: 0, host: "here", log: (line) => lines.push(JSON.parse(line)), runtime: { whoIs: async () => caller } });
  await once(server, "listening");
  const ask = async (as, path) => { caller = as; return (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text(); };
  const until = async (as, path, want) => { for (let i = 0; i < 500; i++) { if ((await ask(as, path)) === want) return; await new Promise((r) => setTimeout(r, 10)); } assert.fail(`${path}: never ${want}; ${JSON.stringify(lines)}`); };
  assert.equal(await ask(original, "/soon"), "no");
  await until(original, "/soon", "yes");
  assert.equal((await client.point.list()).length, 0); // taken once, and given up
  await ask(original, "/fork?round=0&copies=3");
  await ask(original, "/fork?round=0&copies=3");
  await until(original, "/role?round=0", "original");
  const machines = (await client.machine.list()).filter((m) => m.id !== original.id);
  assert.equal(machines.length, 3, JSON.stringify(lines));
  assert.equal(await ask(machines[0], "/fork?round=1&copies=3"), "a copy forks nothing");
  if (spoil.lose) { // copy 1 is lost: another takes its number, on another worker, once however often it is asked for
    await ask(original, "/again?round=0&number=1&try=1");
    await ask(original, "/again?round=0&number=1&try=1");
    let more = [];
    for (let i = 0; i < 300 && more.length < 4; i++) { more = (await client.machine.list()).filter((m) => m.id !== original.id); await new Promise((r) => setTimeout(r, 10)); }
    assert.equal(more.length, 4, JSON.stringify(lines));
    const late = machines.findIndex((m) => m.name.startsWith("round-0-copy-1-of"));
    machines[late] = more.find((m) => m.name.startsWith("round-0-copy-1-try-1-of"));
  }
  const said = [];
  for (const machine of machines) {
    const [, number, who] = (await ask(machine, "/role?round=0")).split(" ");
    const where = machine.on === original.on ? "here" : "elsewhere";
    said.push(`${number}_${who.replace("here", number === "1" && spoil.host ? (where === "here" ? "elsewhere" : "here") : where)}_${number === "1" && spoil.secret ? "bb" : "aa"}_7_5_6`);
  }
  await ask(original, `/done?round=0&secret=aa&pid=7&returned=4&copies=${said.join(",")}&back=5&merged=6&wrong=${spoil.wrong ?? 0}`);
  await until(original, "/cleared?round=0", "yes");
  assert.equal((await client.machine.list()).length, 1); // the lost one too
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
