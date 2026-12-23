// The service against the SDK's own fake control plane: the calls are right and the pass rule can fail.
import assert from "node:assert/strict";
import { once } from "node:events";
import { test } from "node:test";
import { connect } from "virtax";
import { control } from "virtax/testing";
import { serve } from "./service.mjs";

async function round({ spoil = false } = {}) {
  const cluster = await control({});
  const client = await connect({ endpoint: "api.virtax.example", apiKey: "k" });
  const network = await client.network.create({ name: "n" });
  const original = await client.machine.create({
    name: "original", from: await client.image.oci("docker.io/library/busybox:1.37"),
    devices: [client.machine.device.net({ name: "eth0", network })],
  });
  let caller = original;
  const lines = [];
  const server = serve({ client, listen: "127.0.0.1", port: 0, log: (line) => lines.push(JSON.parse(line)), runtime: { whoIs: async () => caller } });
  await once(server, "listening");
  const ask = async (as, path) => { caller = as; return (await fetch(`http://127.0.0.1:${server.address().port}${path}`)).text(); };
  const until = async (as, path, want) => { for (let i = 0; i < 500; i++) { if ((await ask(as, path)) === want) return; await new Promise((r) => setTimeout(r, 10)); } assert.fail(`${path}: never ${want}; ${JSON.stringify(lines)}`); };
  await ask(original, "/fork?round=0&copies=3");
  await ask(original, "/fork?round=0&copies=3");
  let machines = [];
  for (let i = 0; i < 500 && machines.length < 3; i++) { machines = (await client.machine.list()).filter((m) => m.id !== original.id); await new Promise((r) => setTimeout(r, 10)); }
  assert.equal(machines.length, 3, JSON.stringify(lines));
  assert.equal(await ask(machines[0], "/fork?round=1&copies=3"), "a copy forks nothing");
  for (const machine of machines) {
    await until(machine, "/role?round=0", `copy ${machine.name.at(-1)}`);
    await ask(machine, `/report?round=0&number=${machine.name.at(-1)}&secret=${spoil && machine === machines[1] ? "bb" : "aa"}&pid=7`);
  }
  await until(original, "/role?round=0", "original");
  await ask(original, "/report?round=0&number=-1&secret=aa&pid=7");
  await until(original, "/cleared?round=0", "yes");
  assert.equal((await client.machine.list()).length, 1);
  server.close(); await client.close(); await cluster.close();
  return lines;
}

test("a fork is made once, numbered, checked and cleared", async () => {
  const lines = await round();
  assert.equal(lines.length, 1); assert.equal(lines[0].right, true);
});
test("a copy that lost its memory is not right", async () => {
  assert.equal((await round({ spoil: true }))[0].right, false);
});
