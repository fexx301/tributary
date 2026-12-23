// The host service: forks the machine that asks. A machine is known by the address its packets come from, which its worker
// vouches for, so no machine holds a key and none can fork another. Each worker runs one, and each knows only the machines
// beside it: a copy learns its number from its own name, on whichever worker it woke, and answers the original directly.
import { createServer } from "node:http";
import { hostname } from "node:os";

const COPY = /^round-(\d+)-copy-(\d+)(?:-try-\d+)?-of-(mch_\w+)$/;

export function serve({ runtime, control, listen, port = 80, log = console.log, host = hostname() }) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork
  const early = new Map(); // a machine's id -> whether its early point is done with

  async function fork(round) {
    const client = await control;
    const { original, wanted, number } = round;
    const at = (what) => (round.steps[what] = Math.round(performance.now() - round.asked));
    const { network } = await client.machine.net(original, "eth0");
    round.on = (await client.machine.get(original)).on;
    // The copies go round the workers, the original's own first.
    const workers = (await client.node.list()).filter((node) => node.kind === "worker").map((node) => node.name).sort();
    const from = Math.max(0, workers.indexOf(round.on));
    round.point = await client.machine.capture(original, { name: `round ${number}` }, { wait: true });
    at("point ready");
    round.network = network;
    await Promise.all(Array.from({ length: wanted }, (_, copy) => place(round, copy, 0, workers.length ? workers[(from + copy) % workers.length] : undefined)));
    at("copies placed");
    round.placed = true;
  }

  // A program says at its start that it will fork. The first point of a machine saves all of its memory, a later one what
  // changed since: so one is taken now, while the program still loads, and given up once it is in the pool.
  async function soon(id) {
    const client = await control, asked = performance.now();
    const point = await client.machine.capture(id, { name: "early" }, { wait: true });
    await client.point.remove(point);
    log(JSON.stringify({ early: id, ms: Math.round(performance.now() - asked) }));
  }

  async function place(round, copy, tried, on) {
    const client = await control;
    const { number, original, point, network } = round;
    const disk = await client.disk.copy(point.disks.boot, {}, { wait: true });
    const machine = await client.machine.create({
      name: `round-${number}-copy-${copy}${tried ? `-try-${tried}` : ""}-of-${original}`, from: await client.image.point(point, { disk }),
      devices: [client.machine.device.net({ name: "eth0", network })], ...(on && { on }),
    });
    round.made.push({ id: machine.id, copy, on, tried });
  }

  // The original has not heard from a copy. Another takes its number, from the same point, on a worker that has not lost
  // this one yet: the original's own if there is no other. The point is in the pool, so no lost worker takes it along.
  async function again(round, copy, tried) {
    const client = await control;
    const lost = new Set(round.made.filter((made) => made.copy === copy).map((made) => made.on));
    const workers = (await client.node.list()).filter((node) => node.kind === "worker" && node.health === "alive").map((node) => node.name).sort();
    const on = workers.find((name) => !lost.has(name) && name !== round.on) ?? round.on;
    await place(round, copy, tried, on);
    log(JSON.stringify({ round: round.number, again: copy, tried, lost_on: [...lost], on, ms: Math.round(performance.now() - round.asked) }));
  }

  async function clearOne(client, id) { // a machine on a worker that is gone cannot be stopped until the worker is back
    const signal = AbortSignal.timeout(10_000);
    await client.machine.stop(id, { force: true, wait: true, signal });
    await client.machine.remove(id, { disks: "all" });
  }

  async function finish(round, asked) {
    const client = await control;
    const { number, original, wanted, steps, made, on } = round;
    const secret = asked.get("secret"), pid = asked.get("pid");
    const copies = (asked.get("copies") ?? "").split(",").filter(Boolean).map((text) => {
      const [, copy, id, host, secret, pid, back, merged] = /^(\d+)_(mch_\w+)@([^_]+)_([0-9a-f]+)_(\d+)_(\d+)_(\d+)$/.exec(text) ?? [];
      return { copy: Number(copy), id, host, secret, pid, back: Number(back), merged: Number(merged) };
    });
    for (const copy of copies) copy.on = (await client.machine.get(copy.id)).on;
    const right = copies.length === wanted && new Set(copies.map((c) => c.id)).size === wanted && Number(asked.get("wrong")) === 0 &&
      copies.every((c) => {
        const planned = made.find((m) => m.id === c.id);
        return planned?.copy === c.copy && c.id !== original && c.secret === secret && c.pid === pid &&
          c.on === (planned.on ?? c.on) && (c.on === on) === (c.host === host); // the cluster and the server itself agree on where it woke
      });
    log(JSON.stringify({ round: number, right, back_ms: Number(asked.get("back")), merged_ms: Number(asked.get("merged")),
      returned_ms: Number(asked.get("returned")), wrong_words: Number(asked.get("wrong")), elsewhere: copies.filter((c) => c.on !== on).length, steps, original, on, copies }));
    const left = (await Promise.allSettled(made.map(({ id }) => clearOne(client, id)))).flatMap((done, i) => done.status === "rejected" ? [made[i].id] : []);
    if (left.length) log(JSON.stringify({ round: number, left, why: "on a worker that does not answer" }));
    await client.point.remove(round.point);
    round.cleared = true;
  }

  const server = createServer(async (request, response) => {
    const asked = performance.now();
    const url = new URL(request.url, "http://service");
    const number = Number(url.searchParams.get("round"));
    const say = (body, code = 200) => response.writeHead(code, { connection: "close" }).end(body);
    const failed = (doing) => (error) => log(JSON.stringify({ round: number, failed: `${doing}: ${error.message}`, code: error.failure?.code }));
    try {
      const caller = await runtime.whoIs((request.socket.remoteAddress ?? "").replace(/^::ffff:/, ""));
      if (!caller) return say("not a machine here", 403);
      const [, of, copy] = COPY.exec(caller.name ?? "") ?? [];
      if (copy !== undefined) return url.pathname === "/role" && Number(of) === number ? say(`copy ${copy} ${caller.id}@${host}`) : say("a copy forks nothing", 409);
      const round = rounds.get(`${caller.id} ${number}`);
      if (url.pathname === "/soon") {
        if (!early.has(caller.id)) { early.set(caller.id, false); soon(caller.id).catch(failed("early point")).finally(() => early.set(caller.id, true)); }
        return say(early.get(caller.id) ? "yes" : "no");
      }
      if (url.pathname === "/fork") {
        if (!round) {
          const wanted = Number(url.searchParams.get("copies"));
          if (!(Number.isInteger(wanted) && wanted >= 1 && wanted <= 16)) return say("1 to 16 copies", 400);
          const made = { number, wanted, original: caller.id, asked, steps: {}, made: [] };
          rounds.set(`${caller.id} ${number}`, made);
          fork(made).catch(failed("fork"));
        }
        return say("yes");
      }
      if (!round) return say("not known yet", 404);
      if (url.pathname === "/role") return say(round.placed ? "original" : "wait");
      if (url.pathname === "/again") {
        const tried = Number(url.searchParams.get("try")), copy = Number(url.searchParams.get("number"));
        if (!round.placed || !(copy >= 0 && copy < round.wanted)) return say("no such copy", 400);
        const key = `${copy} ${tried}`; // asked twice, done once
        if (!(round.tries ??= new Set()).has(key)) { round.tries.add(key); again(round, copy, tried).catch(failed("again")); }
        return say("yes");
      }
      if (url.pathname === "/done") {
        if (!round.done) finish(round, url.searchParams).catch(failed("finish"));
        round.done = true;
        return say("thanks");
      }
      if (url.pathname === "/cleared") return say(round.cleared ? "yes" : "no");
      return say("no such thing", 404);
    } catch (error) {
      log(JSON.stringify({ asked: request.url, failed: error.message }));
      if (!response.headersSent) say("failed", 500);
    }
  });
  server.listen(port, listen);
  return server;
}

if (process.argv.some((given) => given.startsWith("--worker="))) {
  const { connect, hostServiceRuntime } = await import("virtax");
  const runtime = await hostServiceRuntime();
  serve({ runtime, control: connect(), listen: runtime.listen, port: Number(process.env.TRIBUTARY_PORT ?? 80) });
}
