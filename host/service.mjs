// The host service: forks the machine that asks. A machine is known by the address its packets come from, which its worker
// vouches for, so no machine holds a key and none can fork another. Each worker runs one, and each knows only the machines
// beside it: a copy learns its number from its own name, on whichever worker it woke, and answers the original directly.
import { createServer } from "node:http";
import { hostname } from "node:os";

const FULL = /as many as a region may have/; // what virtax says of a machine whose memory has 64 layers: it takes no point of it then
const COPY = /^round-(\d+)-copy-(\d+)(?:-try-\d+)?-of-(mch_\w+?)(?:-at-([\d-]+))?$/; // at: where its original is now, if not where it was at the point
const HEIR = /^round-(\d+)-heir-(\d+)-of-(mch_\w+)$/; // the first, second... to take the place of the machine that was forked in that round
// Whose point a round's copies come from, and how many originals it has had since that one
function line(machine, number) {
  const [, of, nth, first] = HEIR.exec(machine?.name ?? "") ?? [];
  return Number(of) === number ? { first, nth: Number(nth) } : { first: machine?.id, nth: 0 };
}
const heirsOf = (machines, first, number) => machines.filter((machine) => line(machine, number).nth > 0 && line(machine, number).first === first);

export function serve({ runtime, control, listen, port = 80, log = console.log, host = hostname(), watchEvery = 1000, sweepEvery = 30_000, turnsEvery = 5000, silentFor = 15_000, endedFor = 30_000, most = 500 }) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork
  const since = new Map(); // a machine's id -> points taken of it since there last was nothing left of any
  const taken = new Map(); // a machine's id -> points taken of it in all
  const full = new Map(); // a machine's id -> until when no point is asked for, as it was refused
  const heirs = new Set(); // `${original's id} ${round}` that a new original is being made for, or was, by this service
  const due = new Map(); // the same -> when it is this service's turn to make one
  const settled = new Set(); // `${a new original's id} ${round}` that this service knows nothing of, but that those before it are stopped
  const orphans = new Map(); // the same -> since when copies have asked for one here
  const early = new Map(); // a machine's id -> its early point: taken, once that is settled, and over

  // Workers that can take a copy, the original's own first.
  async function usable(client, first) {
    const nodes = (await client.node.list()).filter((node) => node.kind === "worker" && (node.health ?? "alive") === "alive" && (node.membership ?? "serving") === "serving" && node.placement !== "excluded");
    const names = nodes.map((node) => node.name).sort(), from = Math.max(0, names.indexOf(first));
    return [...names.slice(from), ...names.slice(0, from)];
  }

  // The original's worker can start copies as soon as the point's disk is there; any other once all of it is in the pool.
  async function fork(round) {
    const client = await control;
    const { original, wanted, number } = round;
    const at = (what) => (round.steps[what] = Math.round(performance.now() - round.asked));
    await early.get(original)?.taken;
    if (full.get(original) > performance.now()) throw new Error("virtax takes no point of this machine for now");
    // For each point virtax keeps 64 MiB of the pool for the machine's disk, until the machine is gone. Others need room too.
    if ((taken.get(original) ?? 0) >= most) throw new Error(`this machine has been forked ${most} times, which is all it may`);
    taken.set(original, (taken.get(original) ?? 0) + 1);
    // Each point leaves the machine a layer of memory, and virtax merges them only while no point and no copy has them too. So
    // now and then a round waits for all that earlier ones left; else for all but the last, so that copies do not pile up.
    const before = [...rounds.values()].filter((other) => other.original === original && other.finishing).map((other) => other.finishing);
    if ((since.get(original) ?? 0) >= 7) { await Promise.all(before); since.set(original, 0); } else await before.at(-2);
    since.set(original, (since.get(original) ?? 0) + 1);
    const [{ network }, { on }] = await Promise.all([client.machine.net(original, "eth0"), client.machine.get(original)]);
    const workers = await usable(client, on);
    Object.assign(round, { network, on });
    round.point = await client.machine.capture(original, { name: `round ${number}` });
    at("point taken");
    const stop = new AbortController();
    round.signal = stop.signal;
    round.ready = client.waitForReady(round.point, { signal: stop.signal }).then(() => { round.taken = true; at("point ready"); });
    const placed = Array.from({ length: wanted }, (_, copy) => place(round, copy, 0, workers.length ? workers[copy % workers.length] : undefined));
    round.work.push(...placed.map((one) => one.catch(() => {}))); // the first to fail does not end the others
    const watch = setInterval(async () => {
      if (round.taken) return clearInterval(watch); // then it was not refused
      if (!FULL.test((await client.machine.get(original).catch(() => ({}))).waiting ?? "")) return;
      if ((round.refused = (round.refused ?? 0) + 1) < 5) return; // it may be about to merge them
      full.set(original, performance.now() + 60_000);
      stop.abort(new Error("the memory of this machine has as many layers as virtax allows"));
    }, watchEvery);
    watch.unref();
    try { await Promise.all([round.ready, ...placed]); } finally { clearInterval(watch); }
    at("copies placed");
  }

  // A program says at its start that it will fork. The first point of a machine saves all of its memory, a later one what
  // changed since: so one is taken now, while the program still loads, and given up once it is in the pool.
  async function soon(id) {
    const client = await control, asked = performance.now();
    let point;
    for (let tries = 1; !point; tries++) try {
      point = await client.machine.capture(id, { name: "early" }, { wait: true });
    } catch (error) { // seen of a machine that had only just started: disk-not-whole
      if (tries === 5) throw error;
      await new Promise((resolve) => setTimeout(resolve, 200 * tries));
    }
    await client.point.remove(point);
    log(JSON.stringify({ early: id, ms: Math.round(performance.now() - asked) }));
  }

  async function place(round, copy, tried, on) {
    const client = await control;
    const { number, original, point, network } = round;
    await (on === round.on ? client.waitForReady(await client.disk.get(point.disks.boot), { signal: round.signal }) : round.ready);
    const disk = await client.disk.copy(point.disks.boot, {}, { wait: true });
    try {
      const machine = await client.machine.create({
        name: `round-${number}-copy-${copy}${tried ? `-try-${tried}` : ""}-of-${original}${round.address ? `-at-${round.address.replaceAll(".", "-")}` : ""}`, from: { kind: point.kind, point: point.id, disk: disk.id },
        devices: [client.machine.device.net({ name: "eth0", network })], ...(on && { on }),
      });
      round.made.push({ id: machine.id, copy, on, tried });
      round.steps[`copy ${copy} asked for`] ??= Math.round(performance.now() - round.asked);
    } catch (error) {
      await client.disk.remove(disk).catch(() => {});
      throw error;
    }
  }

  // The original has not heard from a copy. Another takes its number, from the same point, on a worker that has not lost
  // this one yet: the original's own if there is no other. The point is in the pool, so no lost worker takes it along.
  async function again(round, copy, tried) {
    const client = await control;
    const lost = new Set(round.made.filter((made) => made.copy === copy).map((made) => made.on));
    const on = (await usable(client, round.on)).find((name) => !lost.has(name) && name !== round.on) ?? round.on;
    await place(round, copy, tried, on);
    log(JSON.stringify({ round: round.number, again: copy, tried, lost_on: [...lost], on, ms: Math.round(performance.now() - round.asked) }));
  }

  // A copy does not reach its original. If its worker is dead, or lost its power and is back, that program is lost: virtax would
  // begin it anew. But the point of the round is in the pool, and in it the original waits for its copies: a machine from it goes
  // on as the original, and gets copies of its own. A program that has ended, or whose machine somebody stopped, must stay so:
  // then its machine answers and is still the one that `boot` was read in, or is not meant to run.
  // Any service beside a copy can do it, the first of them at once and the others if it does not. A new machine is held still
  // (/role says "wait") until its service has written its round down, and one that finds another beside it goes away again: so no
  // two go on, whichever services act.
  async function inherit(caller, original, number, wanted, boot) {
    const client = await control, key = `${original} ${number}`;
    if (!orphans.has(key)) orphans.set(key, performance.now());
    if (heirs.has(key)) return;
    heirs.add(key);
    let made;
    try {
      const quiet = performance.now() - orphans.get(key), copyOf = ({ name }) => { const [, of, , from] = COPY.exec(name ?? "") ?? []; return Number(of) === number && from; };
      const [nodes, machines, points] = await Promise.all([client.node.list(), client.machine.list(), client.point.list()]);
      const dead = new Set(nodes.filter((node) => node.health === "dead").map((node) => node.name));
      const old = machines.find(({ id }) => id === original);
      if (!old) return;
      const { first, nth } = line(old, number), point = points.find((one) => one.of === first && one.name === `round ${number}`);
      const later = heirsOf(machines, first, number).filter((machine) => line(machine, number).nth > nth);
      const copies = machines.filter((machine) => copyOf(machine) === original);
      const turn = copies.filter(({ on }) => on && !dead.has(on) && on !== old.on).map(({ id }) => id).sort().indexOf(caller.id);
      if (later.some(({ on }) => on && !dead.has(on))) return;
      if (!later.length) { // nobody has decided yet
        let ended = old.wanted === "stopped";
        if (!ended && !dead.has(old.on)) {
          if (old.phase !== "running" || old.wanted !== "running" || old.moving || old.arriving) return void orphans.set(key, performance.now()); // paused, or on its way: it may be back
          const now = await client.machine.fs.readText(original, "/proc/sys/kernel/random/boot_id", { signal: AbortSignal.timeout(5000) }).catch(() => "");
          ended = !boot || now.trim() === boot;
          // After a power cut virtax 0.1.19 can start a machine on a disk that is not whole any more (its issue 2009). It never answers
          if (!ended && !now && quiet < silentFor) return;
        }
        if (ended) return void (quiet > endedFor && (await sweep(original, number, caller.id)));
      }
      if (!point || turn < 0) return;
      // All of them see at about the same moment that it is lost, so each counts its turn from when it did itself
      if (!due.has(key)) due.set(key, performance.now() + turn * turnsEvery);
      if (performance.now() < due.get(key)) return;
      if (Object.keys(point.disks).length > 1) { made = "none"; return void log(JSON.stringify({ round: number, failed: "heir: a machine with more than its boot disk" })); }
      const { network } = await client.machine.net(caller.id, "eth0"), asked = performance.now();
      const disk = await client.disk.copy(point.disks.boot, {}, { wait: true }), name = `round-${number}-heir-${Math.max(nth, ...later.map((one) => line(one, number).nth)) + 1}-of-${first}`;
      const heir = await client.machine.create({ name, on: caller.on, from: { kind: point.kind, point: point.id, disk: disk.id }, devices: [client.machine.device.net({ name: "eth0", network })] })
        .catch(async (error) => { await client.disk.remove(disk).catch(() => {}); throw error; });
      made = heir.id;
      if ((await client.machine.list()).some((machine) => machine.name === name && machine.id !== heir.id)) { // of two, at least one sees the other. If both do, both begin again
        due.set(key, performance.now() + Math.random() * copies.length * turnsEvery);
        await clearOne(client, heir.id);
        made = undefined;
        return;
      }
      // The old one runs from the start again, or could: it is stopped for good, and before the new one goes on, unless it is on a dead worker
      const stop = ({ id }) => client.machine.stop(id, { force: true, wait: true, signal: AbortSignal.timeout(10_000) });
      const gone = [old, ...later];
      if (!dead.has(old.on)) while (!(await stop(old).then(() => true, (error) => error.failure?.class === "missing"))) if ((await client.node.list()).some((node) => node.name === old.on && node.health === "dead")) break;
      const round = { number, wanted, original: heir.id, asked, steps: {}, made: [], tries: new Set(), work: [], network, on: caller.on, point, ready: Promise.resolve(), taken: true };
      round.address = (await client.machine.net(heir.id, "eth0")).ip;
      rounds.set(`${heir.id} ${number}`, round);
      log(JSON.stringify({ round: number, heir: heir.id, name, of: original, lost_on: old.on, on: caller.on, address: round.address }));
      const workers = await usable(client, caller.on);
      round.work.push(...Array.from({ length: wanted }, (_, copy) => place(round, copy, 0, workers[copy % workers.length]).catch((error) => log(JSON.stringify({ round: number, failed: `place: ${error.message}` })))));
      const clear = async () => (await Promise.allSettled([...gone.map(stop), ...copies.map(({ id }) => clearOne(client, id))])).every((done) => done.status === "fulfilled" || done.reason.failure?.class === "missing");
      const again = async () => { if (!(await clear())) setTimeout(again, sweepEvery).unref(); }; // their workers may be gone for long
      again();
    } finally { if (!made) heirs.delete(key); }
  }

  // This service began again between making a new original and writing its round down. It runs the region itself, and by then
  // those before it must not run.
  async function alone(caller, number) {
    const client = await control, machines = await client.machine.list(), { first, nth } = line(caller, number);
    const before = machines.filter((machine) => machine.id === first || (line(machine, number).first === first && line(machine, number).nth < nth));
    const dead = new Set((await client.node.list()).filter((node) => node.health === "dead").map((node) => node.name));
    await Promise.all(before.map(({ id, on }) => { const stopped = client.machine.stop(id, { force: true, wait: true, signal: AbortSignal.timeout(10_000) }); return dead.has(on) ? stopped.catch(() => {}) : stopped; }));
    settled.add(`${caller.id} ${number}`);
  }

  async function clearOne(client, id) { // a machine on a worker that is gone cannot be stopped until the worker is back
    const signal = AbortSignal.timeout(10_000);
    await client.machine.stop(id, { force: true, wait: true, signal });
    await client.machine.remove(id, { disks: "all" });
  }

  async function finish(round, asked) {
    const client = await control;
    for (let seen = 0; seen < round.work.length;) { seen = round.work.length; await Promise.allSettled(round.work); } // a copy still being started would otherwise be left behind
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
    const left = (await Promise.allSettled(made.map(({ id }) => clearOne(client, id)))).flatMap((done, i) => done.status === "rejected" ? [{ id: made[i].id, why: done.reason.message }] : []);
    if (left.length) { // on a worker that is gone, or a cluster that is slow: until they are, they hold memory, and layers of the original's
      log(JSON.stringify({ round: number, left: left.map(({ id }) => id), why: left[0].why }));
      const again = setInterval(() => sweep(original, number).then((over) => { if (over) clearInterval(again); }, () => {}), sweepEvery);
      again.unref();
    }
    if (round.point) await client.point.remove(round.point);
    round.cleared = true;
  }

  // What is left of a round that nobody here keeps: the original's program ended in the middle of it, or this service did.
  async function sweep(original, number, only) {
    const client = await control;
    const left = async () => (await client.machine.list()).filter(({ name }) => { const [, of, , from] = COPY.exec(name ?? "") ?? []; return from === original && Number(of) === number; });
    await Promise.allSettled((await left()).filter(({ id }) => !only || id === only).map(({ id }) => clearOne(client, id)));
    const over = !(await left()).length;
    const machines = await client.machine.list(), { first, nth } = line(machines.find(({ id }) => id === original) ?? { id: original }, number);
    const needed = heirsOf(machines, first, number).some((machine) => line(machine, number).nth > nth); // by one that took its place
    if (over && !needed) for (const point of await client.point.list()) if (point.of === first && point.name === `round ${number}`) await client.point.remove(point);
    if (over) log(JSON.stringify({ round: number, swept: only ?? "all", original }));
    return over;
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
      const [, of, copy, from, at] = COPY.exec(caller.name ?? "") ?? [];
      if (copy !== undefined) { // it may wake in the original's request for the very fork that made it
        if (Number(of) !== number || !["/role", "/fork", "/alone", "/heir"].includes(url.pathname)) return say("a copy forks nothing", 409);
        if (url.pathname === "/alone") { // it has not reached its original for long: by then that is gone, or has given its number to another
          if (!early.has(caller.id)) { early.set(caller.id, {}); sweep(from, number, caller.id).catch((error) => { early.delete(caller.id); failed("sweep")(error); }); }
          return say("yes");
        }
        if (url.pathname === "/fork") return say("yes");
        if (url.pathname === "/heir") {
          const wanted = Number(url.searchParams.get("copies"));
          if (!(Number.isInteger(wanted) && wanted >= 1 && wanted <= 16)) return say("1 to 16 copies", 400);
          inherit(caller, from, number, wanted, url.searchParams.get("boot")).catch(failed("heir"));
          return say("yes");
        }
        const round = rounds.get(`${from} ${number}`);
        if (round) round.taken = true;
        return say(`copy ${copy} ${caller.id}@${host}${at ? ` ${at.replaceAll("-", ".")}` : ""}`);
      }
      if (url.pathname !== "/soon" && !Number.isInteger(number)) return say("no such round", 400);
      const round = rounds.get(`${caller.id} ${number}`);
      const inherited = line(caller, number).nth > 0;
      if (url.pathname === "/soon") {
        if (!early.has(caller.id)) { const one = {}; early.set(caller.id, one); one.taken = soon(caller.id).catch(failed("early point")).finally(() => (one.over = true)); }
        return say(early.get(caller.id).over ? "yes" : "no");
      }
      if (url.pathname === "/fork") {
        if (!round && !inherited) {
          const wanted = Number(url.searchParams.get("copies"));
          if (!(Number.isInteger(wanted) && wanted >= 1 && wanted <= 16)) return say("1 to 16 copies", 400);
          const made = { number, wanted, original: caller.id, asked, steps: {}, made: [], tries: new Set() };
          rounds.set(`${caller.id} ${number}`, made); // for good: a request that comes late must not fork again
          made.work = [];
          made.work.push(fork(made).catch((error) => { made.failed = true; failed("fork")(error); }));
        }
        return say("yes");
      }
      if (!round && inherited && !settled.has(`${caller.id} ${number}`) && ["/fork", "/role"].includes(url.pathname)) { // it woke before its round was written down
        if (![...heirs].some((key) => key.endsWith(` ${number}`))) await alone(caller, number).catch(failed("alone"));
        return say(url.pathname === "/fork" ? "yes" : "wait");
      }
      if (!round && url.pathname === "/done") sweep(caller.id, number).catch(failed("sweep"));
      if (!round) return say("failed"); // from before this service started: the original does the work itself
      // A point is answered for before the memory is saved. An original that went on by then would be saved as one that had,
      // and every copy would take itself for it. So it waits until a copy has woken, or all of the point is in the pool.
      if (url.pathname === "/role") return say(round.failed ? "failed" : round.taken ? "original" : "wait");
      if (url.pathname === "/again") {
        const tried = Number(url.searchParams.get("try")), copy = Number(url.searchParams.get("number"));
        if (!round.point || !Number.isInteger(tried) || !(Number.isInteger(copy) && copy >= 0 && copy < round.wanted)) return say("no such copy", 400);
        const key = `${copy} ${tried}`; // asked twice, done once
        if (!round.finishing && !round.tries.has(key)) { round.tries.add(key); round.work.push(again(round, copy, tried).catch(failed("again"))); }
        return say("yes");
      }
      if (url.pathname === "/done") {
        round.finishing ??= finish(round, url.searchParams).catch(failed("finish"));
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
