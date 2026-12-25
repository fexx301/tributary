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
const copiesOf = (machines, original, number) => machines.filter(({ name }) => { const [, of, , from] = COPY.exec(name ?? "") ?? []; return from === original && Number(of) === number; });
const ORDER = "tributary-order"; // of two rounds of one original the later is told by this, a time of its service's
const heirsOf = (machines, first, number) => machines.filter((machine) => line(machine, number).nth > 0 && line(machine, number).first === first);

export function serve({ runtime, control, listen, port = 80, log = console.log, host = hostname(), watchEvery = 1000, sweepEvery = 30_000, turnsEvery = 5000, silentFor = 15_000, endedFor = 30_000, forgetAfter = 10_000, watchFor = 30_000, changesMost = 12, most = 500, atOnce = 4 }) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork
  const since = new Map(); // a machine's id -> points taken of it since there last was nothing left of any
  const taken = new Map(); // a machine's id -> points taken of it in all
  const full = new Map(); // a machine's id -> until when no point is asked for, as it was refused
  const heirs = new Set(); // `${original's id} ${round}` that a new original is being made for, or was, by this service
  const lost = new Map(); // the same -> what this service has learned of an original that copies do not reach
  const watches = new Map(); // an original's id -> the copy that stays for some of its regions, with its round, its point, since when, and how many there were
  const settling = new Set(), settled = new Set(); // `${an heir's id} ${round}` that this service has not written down, and sees to or has seen to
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
    // A program has one region at a time, and the copies of the last are cleared away meanwhile. Who asks for more is none, and each
    // could be 16 machines. Or programs were ended in the middle of one: their copies see to it that they are gone.
    const open = () => [...rounds.values()].filter((other) => other.original === original && !other.failed && !other.cleared);
    if (open().indexOf(round) >= atOnce) {
      const there = new Set((await client.machine.list()).map(({ id }) => id));
      for (const other of open()) if (other !== round && other.steps["copies placed"] && !other.made.some(({ id }) => there.has(id))) other.cleared = true;
      if (open().indexOf(round) >= atOnce) throw new Error(`this machine has ${atOnce} regions under way, which is all it may`);
    }
    taken.set(original, (taken.get(original) ?? 0) + 1);
    // Each point leaves the machine a layer of memory, and virtax merges them only while no point and no copy has them too. So
    // now and then a round waits for all that earlier ones left; else for all but the last, so that copies do not pile up.
    const before = [...rounds.values()].filter((other) => other.original === original && other.finishing).map((other) => other.finishing);
    // A copy on watch and its point stay meanwhile (see relieve): virtax can still merge the layers that came after that point. So
    // the watch changes only now and then, right after such a wait. What lies under it can not be merged until it is gone, and once
    // in many changes it has to go first: for about a second, until the new copies run, nobody would see the original's server die.
    const guard = watches.get(original);
    round.changes = !guard || ++guard.regions >= 8 || performance.now() - guard.since >= watchFor;
    if ((since.get(original) ?? 0) >= 7 || (guard && round.changes)) {
      await Promise.all(before);
      if (guard?.nth >= changesMost && round.changes) await relieve(client, original);
      since.set(original, 0);
    } else await before.at(-2);
    since.set(original, (since.get(original) ?? 0) + 1);
    const [{ network }, { on }] = await Promise.all([client.machine.net(original, "eth0"), client.machine.get(original)]);
    const workers = await usable(client, on);
    if (guard && !workers.includes(guard.on)) round.changes = true; // the watch's own server is gone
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
      relieve(client, original).catch(() => {});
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
        labels: { [ORDER]: String(round.order) },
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
  // on as the original, an heir, and gets copies of its own. A program that has ended, or whose machine is not meant to run, must
  // stay so. It has ended if its machine answers, and is still the one that `boot` was read in.
  // Any service beside a copy can do it, and they take turns. An heir is held still (/role says "wait") until its service has
  // written its round down, and one that finds another beside it goes away: of two, at least one sees the other. Whatever fails
  // before that, the heir is removed, and it begins again with the next time a copy asks.
  async function inherit(caller, original, number, wanted, boot, open) {
    const client = await control, key = `${original} ${number}`, now = performance.now();
    let seen = lost.get(key); // since when copies ask here, without a pause, and what was learned
    if (!seen || now - seen.last > forgetAfter) lost.set(key, (seen = { since: now }));
    seen.last = now;
    if (heirs.has(key)) return;
    heirs.add(key);
    let heir, done = false;
    try {
      const [nodes, machines, points] = await Promise.all([client.node.list(), client.machine.list(), client.point.list()]);
      const dead = new Set(nodes.filter((node) => node.health === "dead").map((node) => node.name));
      const old = machines.find(({ id }) => id === original);
      const leave = async () => { if (now - seen.since > endedFor) insist(() => sweep(original, number, caller.id)); };
      if (!old) return void (await leave());
      const lives = (machine) => machine.on && !dead.has(machine.on);
      // Copies of two of its regions can be left, and each could make an heir. The later one's act, and an heir that finds one of
      // another region beside it goes away too. Once one goes on, which the old one's being stopped tells, the others are of no use
      const its = HEIR.exec(old.name ?? "") ?? [];
      const rival = (machine) => { const [, of, th, whose] = HEIR.exec(machine.name ?? "") ?? []; return of && Number(of) !== number && lives(machine) && (whose === original || (whose === its[3] && of === its[1] && Number(th) > Number(its[2]))); };
      if (machines.some(rival)) return void (old.wanted !== "running" && (await sweep(original, number, caller.id)));
      const order = (machine) => Number(machine.labels?.[ORDER] ?? 0), mine = order(machines.find(({ id }) => id === caller.id) ?? {});
      if (machines.some((machine) => COPY.exec(machine.name ?? "")?.[3] === original && lives(machine) && machine.on !== old.on && machine.phase === "running" && order(machine) > mine)) return void (!dead.has(old.on) && (await leave()));
      const { first, nth } = line(old, number), point = points.find((one) => one.of === first && one.name === `round ${number}`);
      const later = heirsOf(machines, first, number).filter((machine) => line(machine, number).nth > nth);
      if (later.some((machine) => machine.on && !dead.has(machine.on) && !machine.calledOff)) return;
      const never = old.calledOff?.doing === "start"; // an heir that virtax could not start: "stopped" says nothing of its program then
      if (!later.length && !never) { // nobody has decided yet that it is lost
        if (old.wanted === "stopped") seen.ended = true;
        if (old.wanted !== "running") return void (old.wanted === "stopped" && (await leave()));
        if (!seen.ended && !dead.has(old.on)) {
          if (old.phase !== "running" || old.moving || old.arriving) return void (seen.since = now); // it may be back
          const is = (await client.machine.fs.readText(original, "/proc/sys/kernel/random/boot_id", { signal: AbortSignal.timeout(5000) }).catch(() => "")).trim();
          if (boot && is === boot && open) return void (seen.since = now); // it lives, and is only not listening between two regions
          seen.ended = !boot || is === boot;
          // After a power cut virtax 0.1.19 can start a machine on a disk that is not whole any more (its issue 2009). It never answers
          if (!is && now - seen.since < silentFor) return;
        }
        if (seen.ended) return void (await leave());
      }
      if (!point) return void (await leave());
      const copies = copiesOf(machines, original, number);
      const turn = copies.filter(({ on }) => on && !dead.has(on) && on !== old.on).map(({ id }) => id).sort().indexOf(caller.id);
      seen.due ??= now + turn * turnsEvery;
      if (turn < 0 || now < seen.due) return;

      const asked = performance.now(), { network, egress, names } = await client.machine.net(original, "eth0");
      const disk = await client.disk.copy(point.disks.boot, {}, { wait: true }), name = `round-${number}-heir-${Math.max(nth, ...later.map((one) => line(one, number).nth)) + 1}-of-${first}`;
      heir = await client.machine.create({ name, on: caller.on, from: { kind: point.kind, point: point.id, disk: disk.id }, devices: [client.machine.device.net({ name: "eth0", network, egress, names })] })
        .catch(async (error) => { await client.disk.remove(disk).catch(() => {}); throw error; });
      const beside = await client.machine.list();
      if (beside.some((machine) => machine.id !== heir.id && (machine.name === name || rival(machine)))) return void (seen.due = performance.now() + Math.random() * copies.length * turnsEvery);
      if (!later.length && !never && beside.find(({ id }) => id === original)?.wanted !== "running") return; // stopped by somebody meanwhile
      // The old one runs from the start again, or could. It is stopped for good, before the heir goes on if its worker lives
      const stop = ({ id }) => client.machine.stop(id, { force: true, wait: true, signal: AbortSignal.timeout(10_000) }).then(() => true, (error) => error.failure?.class === "missing");
      while (!dead.has(old.on) && !(await stop(old))) {
        await sleep(500);
        if ((await client.node.list()).some((node) => node.name === old.on && node.health === "dead")) break;
      }
      const round = { number, wanted, original: heir.id, order: Date.now(), asked, steps: {}, made: [], tries: new Set(), work: [], changes: true, network, on: caller.on, point, ready: Promise.resolve(), taken: true };
      round.address = (await client.machine.net(heir.id, "eth0")).ip;
      rounds.set(`${heir.id} ${number}`, round);
      done = true;
      log(JSON.stringify({ round: number, heir: heir.id, name, of: original, lost_on: old.on, on: caller.on, address: round.address }));
      insist(async () => (await Promise.all([old, ...later].map(stop))).every(Boolean)); // their workers may be gone for long
      const workers = await usable(client, caller.on).catch(() => [caller.on]);
      round.work.push(...Array.from({ length: wanted }, (_, copy) => place(round, copy, 0, workers[copy % workers.length]).catch((error) => log(JSON.stringify({ round: number, failed: `place: ${error.message}` })))));
      await Promise.all(round.work); // until then the old ones are who would ask for the next heir
      insist(() => forget(client, original, point.id));
    } finally {
      if (heir && !done) await clearOne(client, heir.id).catch(() => {}); // if that fails too, alone() sees to it
      if (!done) heirs.delete(key);
    }
  }
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms).unref());
  const insist = async (what) => { while (!(await what().catch(() => false))) await sleep(sweepEvery); };
  // All that is left of an original that another has taken the place of: copies of any region, also such as its service was clearing
  // away as it died, which virtax starts again with their server; and points, but for the one that is still needed
  async function forget(client, original, but) {
    const copies = (await client.machine.list()).filter(({ name }) => COPY.exec(name ?? "")?.[3] === original);
    const points = (await client.point.list()).filter((point) => point.of === original && point.id !== but && /^round \d+$/.test(point.name ?? ""));
    const gone = await Promise.all(copies.map(({ id }) => cleared(client, id)));
    await Promise.all(points.map((point) => client.point.remove(point)));
    return gone.every(Boolean);
  }
  const cleared = (client, id) => clearOne(client, id).then(() => true, (error) => error.failure?.class === "missing");

  // An heir whose round this service has not written down: it began again in between, or never heard that it was made. If it is
  // the only one it runs the region itself, once those before it are stopped; else it goes away.
  async function alone(caller, number) {
    const key = `${caller.id} ${number}`;
    if (settling.has(key)) return;
    settling.add(key);
    try {
      const client = await control, { first, nth } = line(caller, number);
      const [nodes, machines, points] = await Promise.all([client.node.list(), client.machine.list(), client.point.list()]);
      const dead = new Set(nodes.filter((node) => node.health === "dead").map((node) => node.name));
      const point = points.find((one) => one.of === first && one.name === `round ${number}`);
      if (!point) return void settled.add(key); // so it is no heir, whatever its name
      if (heirsOf(machines, first, number).some((one) => one.id !== caller.id && line(one, number).nth >= nth && one.on && !dead.has(one.on) && !one.calledOff)) return void (await clearOne(client, caller.id));
      const before = machines.filter((one) => one.id === first || (line(one, number).first === first && line(one, number).nth < nth));
      const stop = ({ id, on }) => client.machine.stop(id, { force: true, wait: true, signal: AbortSignal.timeout(10_000) }).then(() => true, (error) => { if (dead.has(on) || error.failure?.class === "missing") return error.failure?.class === "missing"; throw error; });
      if (!(await Promise.all(before.map(stop))).every(Boolean)) insist(async () => (await Promise.all(before.map(stop))).every(Boolean));
      settled.add(key);
      for (const { id } of before) insist(() => forget(client, id));
    } finally { settling.delete(key); }
  }

  async function clearOne(client, id) { // a machine on a worker that is gone cannot be stopped until the worker is back
    const signal = AbortSignal.timeout(10_000);
    await client.machine.stop(id, { force: true, wait: true, signal });
    await client.machine.remove(id, { disks: "all" });
  }

  // Between two regions nobody would see the original's server die. So if it wants an heir, one copy on another worker stays when a
  // region is over, with its point, and does no work: `inherit` finds all it needs. It stays for some regions, and an heir made
  // from it does again what came after its own.
  async function relieve(client, original, next) {
    const watch = watches.get(original);
    if (next) watches.set(original, next); else watches.delete(original);
    if (!watch) return;
    if (!(await cleared(client, watch.id)) || !(await client.point.remove(watch.point).then(() => true, () => false))) insist(() => sweep(original, watch.number));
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
    const watch = asked.get("watch") === "1" && round.changes && right && made.find((one) => one.on !== on && copies.some(({ id }) => id === one.id));
    const over = made.filter((one) => one !== watch);
    const left = (await Promise.allSettled(over.map(({ id }) => clearOne(client, id)))).flatMap((done, i) => done.status === "rejected" ? [{ id: over[i].id, why: done.reason.message }] : []);
    if (left.length) { // on a worker that is gone, or a cluster that is slow: until they are, they hold memory, and layers of the original's
      log(JSON.stringify({ round: number, left: left.map(({ id }) => id), why: left[0].why }));
      insist(async () => (await Promise.all(left.map(({ id }) => cleared(client, id)))).every(Boolean));
    }
    if (watch) await relieve(client, original, { id: watch.id, on: watch.on, number, point: round.point, since: performance.now(), regions: 0, nth: (watches.get(original)?.nth ?? 0) + 1 });
    else if (round.point) await client.point.remove(round.point);
    round.cleared = true;
  }

  // What is left of a round that nobody here keeps: the original's program ended in the middle of it, or this service did.
  async function sweep(original, number, only) {
    const client = await control;
    const left = async () => copiesOf(await client.machine.list(), original, number);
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
          if (!early.has(caller.id)) { early.set(caller.id, {}); sweep(from, number, caller.id).then((over) => { if (!over) early.delete(caller.id); }, (error) => { early.delete(caller.id); failed("sweep")(error); }); }
          return say("yes");
        }
        if (url.pathname === "/fork") return say("yes");
        if (url.pathname === "/heir") {
          const wanted = Number(url.searchParams.get("copies"));
          if (!(Number.isInteger(wanted) && wanted >= 1 && wanted <= 16)) return say("1 to 16 copies", 400);
          inherit(caller, from, number, wanted, url.searchParams.get("boot"), url.searchParams.get("open") === "1").catch(failed("heir"));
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
          const made = { number, wanted, original: caller.id, order: Date.now(), asked, steps: {}, made: [], tries: new Set() };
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
        return say(round.changes ? "watch" : "thanks"); // whether one of its copies may be the watch from now on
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
