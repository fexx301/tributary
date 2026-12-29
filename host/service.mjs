// The host service: forks the machine that asks. A machine is known by the address its packets come from, which its worker
// vouches for, so no machine holds a key and none can fork another. Each worker runs one, and each knows only the machines
// beside it: a copy learns its number from its own name, on whichever worker it woke, and answers the original directly.
//
// To read it: `answerProgram`, near the end, is all that a program can ask for. `fork` is what it asks for first, and `finish`
// what comes last. What happens when the program's own server dies is told by `inherit`, in steps with names.
import { createServer } from "node:http";
import { hostname } from "node:os";

// What virtax says of a machine whose memory has 64 layers: it takes no point of it then
const FULL = /as many as a region may have/;
// A machine's name tells what it is. A copy, and where its original is now, if that is not where it was at the point:
const COPY = /^round-(\d+)-copy-(\d+)(?:-try-\d+)?-of-(mch_\w+?)(?:-at-([\d-]+))?$/;
// or an heir, the first, second... to take the place of the machine that was forked in that round
const HEIR = /^round-(\d+)-heir-(\d+)-of-(mch_\w+)$/;
const ORDER = "tributary-order"; // a label: of two rounds of one original the later is told by this, a time of its service's

function copyOf({ name }) { // undefined if it is none
  const [is, number, copy, original, at] = COPY.exec(name ?? "") ?? [];
  return is && { number: Number(number), copy: Number(copy), original, at: at?.replaceAll("-", ".") };
}
function heirOf({ name }) {
  const [is, number, nth, first] = HEIR.exec(name ?? "") ?? [];
  return is && { number: Number(number), nth: Number(nth), first };
}
// Whose point a round's copies come from, and how many originals it has had since that one
function line(machine, number) {
  const heir = heirOf(machine);
  return heir?.number === number ? { first: heir.first, nth: heir.nth } : { first: machine.id, nth: 0 };
}
const copiesOf = (machines, original, number) =>
  machines.filter((one) => { const copy = copyOf(one); return copy?.original === original && copy.number === number; });
const heirsOf = (machines, first, number) =>
  machines.filter((one) => { const its = line(one, number); return its.nth > 0 && its.first === first; });
const pointOf = (points, first, number) => points.find((one) => one.of === first && one.name === `round ${number}`);
const deadOf = (nodes) => new Set(nodes.filter((node) => node.health === "dead").map((node) => node.name));

/* What is asked of virtax in more than one place. */

const missing = (error) => error.failure?.class === "missing";
const stop = (client, id) => client.machine.stop(id, { force: true, wait: true, signal: AbortSignal.timeout(10_000) });
const stopped = (client, { id }) => stop(client, id).then(() => true, missing); // or it is gone already
async function clearOne(client, id) { // a machine on a worker that is gone cannot be stopped until the worker is back
  await stop(client, id);
  await client.machine.remove(id, { disks: "all" });
}
const cleared = (client, id) => clearOne(client, id).then(() => true, missing);

// A machine from a point, with a disk of its own. If it cannot be made the disk goes too
async function startFrom(client, point, net, more) {
  const disk = await client.disk.copy(point.disks.boot, {}, { wait: true });
  try {
    return await client.machine.create({
      ...more, from: { kind: point.kind, point: point.id, disk: disk.id },
      devices: [client.machine.device.net({ name: "eth0", ...net })],
    });
  } catch (error) {
    await client.disk.remove(disk).catch(() => {});
    throw error;
  }
}

// Workers that can take a copy, the original's own first
async function usable(client, first) {
  const serves = (node) => node.kind === "worker" && (node.health ?? "alive") === "alive" &&
    (node.membership ?? "serving") === "serving" && node.placement !== "excluded";
  const names = (await client.node.list()).filter(serves).map((node) => node.name).sort();
  const from = Math.max(0, names.indexOf(first));
  return [...names.slice(from), ...names.slice(0, from)];
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms).unref());
const passed = (round) => Math.round(performance.now() - round.asked); // ms since the program asked for it

export function serve({
  runtime, control, listen, port = 80, log = console.log, host = hostname(),
  most = 500, atOnce = 4, // how often a machine may be forked in all, and how many of its regions may be under way
  watchEvery = 1000, sweepEvery = 30_000, // ms from one look to the next: is a point refused; can what is left be cleared
  // `inherit`, in ms: how long each service has before the next one's turn; how long a machine may take to answer; how long a
  // copy whose program has ended stays; and after which pause it is a new case
  turnsEvery = 5000, silentFor = 15_000, endedFor = 30_000, forgetAfter = 10_000,
  watchFor = 30_000, changesMost = 12, // how long a copy stays on watch, and after how many changes there is none for a moment
}) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork
  const early = new Map(); // a machine's id -> its early point: taken, once that is settled, and over
  const taken = new Map(); // a machine's id -> points taken of it in all
  const since = new Map(); // a machine's id -> points taken of it since there last was nothing left of any
  const full = new Map(); // a machine's id -> until when no point is asked for, as it was refused
  const sweeping = new Set(); // copies that reach no original, and that this service sees to
  // An original's id -> the copy that stays for some of its regions: its id, worker, round and point, since when, for how many
  // regions, and the how manieth it is
  const watches = new Map();
  const heirs = new Set(); // `${original's id} ${round}` that a new original is being made for, or was, by this service
  const lost = new Map(); // the same -> what this service has learned of an original that copies do not reach
  const settling = new Set(), settled = new Set(); // `${an heir's id} ${round}` not written down here, and seen to or done with

  const note = (what) => log(JSON.stringify(what));
  const insist = async (what) => { while (!(await what().catch(() => false))) await sleep(sweepEvery); };

  /* A program forks its machine. */

  async function fork(round) {
    const client = await control;
    const { original, wanted, number } = round;
    await early.get(original)?.taken;
    await admit(client, round);
    const guard = await letLayersMerge(client, round);
    const [{ network }, { on }] = await Promise.all([client.machine.net(original, "eth0"), client.machine.get(original)]);
    const workers = await usable(client, on);
    if (guard && !workers.includes(guard.on)) round.changes = true; // the watch's own server is gone
    Object.assign(round, { network, on });

    round.point = await client.machine.capture(original, { name: `round ${number}` });
    round.steps["point taken"] = passed(round);
    const refusal = new AbortController();
    round.signal = refusal.signal;
    round.ready = client.waitForReady(round.point, { signal: refusal.signal })
      .then(() => { round.taken = true; round.steps["point ready"] = passed(round); });
    const placed = Array.from({ length: wanted }, (_, copy) => place(round, copy, 0, workers[copy % workers.length]));
    round.work.push(...placed.map((one) => one.catch(() => {}))); // the first to fail does not end the others
    const looking = lookForRefusal(client, round, refusal);
    try { await Promise.all([round.ready, ...placed]); } finally { clearInterval(looking); }
    round.steps["copies placed"] = passed(round);
  }

  // Throws if this machine may not be forked now. The program then does the region itself
  async function admit(client, round) {
    const { original } = round;
    if (full.get(original) > performance.now()) throw new Error("virtax takes no point of this machine for now");
    // For each point virtax can keep 64 MiB of the pool for the machine's disk, until the machine is gone: since 0.1.21 only if
    // that was written since the last. Others need room too.
    if ((taken.get(original) ?? 0) >= most) throw new Error(`this machine has been forked ${most} times, which is all it may`);
    // A program has one region at a time, and the copies of the last are cleared away meanwhile. Who asks for more is none, and
    // each could be 16 machines. Or programs were ended in the middle of one: their copies see to it that they are gone.
    const open = () => [...rounds.values()].filter((one) => one.original === original && !one.failed && !one.cleared);
    if (open().indexOf(round) >= atOnce) {
      const there = new Set((await client.machine.list()).map(({ id }) => id));
      const gone = (one) => one.steps["copies placed"] && !one.made.some(({ id }) => there.has(id));
      for (const one of open()) if (one !== round && gone(one)) one.cleared = true;
      if (open().indexOf(round) >= atOnce) throw new Error(`this machine has ${atOnce} regions under way, which is all it may`);
    }
    taken.set(original, (taken.get(original) ?? 0) + 1);
  }

  // Each point leaves the machine a layer of memory, and virtax merges them only while no point and no copy has them too. So
  // now and then a round waits for all that earlier ones left; else for all but the last, so that copies do not pile up.
  // A copy on watch and its point stay meanwhile (see relieve): virtax can still merge the layers that came after that point. So
  // the watch changes only now and then, right after such a wait. What lies under it can not be merged until it is gone, and once
  // in many changes it has to go first: for about a second, until the new copies run, nobody would see the original's server die.
  async function letLayersMerge(client, round) {
    const { original } = round, guard = watches.get(original);
    const before = [...rounds.values()].filter((one) => one.original === original && one.finishing).map((one) => one.finishing);
    round.changes = !guard || ++guard.regions >= 8 || performance.now() - guard.since >= watchFor;
    if ((since.get(original) ?? 0) >= 7 || (guard && round.changes)) {
      await Promise.all(before);
      if (guard?.nth >= changesMost && round.changes) await relieve(client, original);
      since.set(original, 0);
    } else await before.at(-2);
    since.set(original, (since.get(original) ?? 0) + 1);
    return guard;
  }

  // virtax does not refuse a point of a machine that has too many layers: it waits until they are merged, which can be for ever
  function lookForRefusal(client, round, refusal) {
    const { original } = round;
    const looking = setInterval(async () => {
      if (round.taken) return clearInterval(looking); // then it was not refused
      const { waiting } = await client.machine.get(original).catch(() => ({}));
      if (!FULL.test(waiting ?? "")) return;
      if ((round.refused = (round.refused ?? 0) + 1) < 5) return; // it may be about to merge them
      full.set(original, performance.now() + 60_000);
      relieve(client, original).catch(() => {});
      refusal.abort(new Error("the memory of this machine has as many layers as virtax allows"));
    }, watchEvery);
    looking.unref();
    return looking;
  }

  // The original's worker can start copies as soon as the point's disk is there; any other once all of it is in the pool.
  async function place(round, copy, tried, on) {
    const client = await control;
    const { number, original, point, network, address } = round;
    if (on === round.on) await client.waitForReady(await client.disk.get(point.disks.boot), { signal: round.signal });
    else await round.ready;
    const name = `round-${number}-copy-${copy}${tried ? `-try-${tried}` : ""}-of-${original}` +
      (address ? `-at-${address.replaceAll(".", "-")}` : "");
    const labels = { [ORDER]: String(round.order) };
    const start = (where) => startFrom(client, point, { network }, { name, labels, ...(where && { on: where }) });
    const { id } = await start(on).catch(async (error) => {
      if (!on || error.failure?.code !== "no-room") throw error;
      await round.ready; // that worker is full: since 0.1.25 it promises no more memory than it has. Let virtax choose another
      const made = await start();
      ({ on } = await client.machine.get(made.id));
      return made;
    });
    round.made.push({ id, copy, on, tried });
    round.steps[`copy ${copy} asked for`] ??= passed(round);
  }

  // The original has not heard from a copy. Another takes its number, from the same point, on a worker that has not lost
  // this one yet: the original's own if there is no other. The point is in the pool, so no lost worker takes it along.
  async function again(round, copy, tried) {
    const client = await control;
    const lostOn = new Set(round.made.filter((one) => one.copy === copy).map((one) => one.on));
    const on = (await usable(client, round.on)).find((name) => !lostOn.has(name) && name !== round.on) ?? round.on;
    await place(round, copy, tried, on);
    note({ round: round.number, again: copy, tried, lost_on: [...lostOn], on, ms: passed(round) });
  }

  // A program says at its start that it will fork. The first point of a machine saves all of its memory, a later one what
  // changed since: so one is taken now, while the program still loads, and given up once it is in the pool.
  async function soon(id) {
    const client = await control, asked = performance.now();
    let point;
    for (let tries = 1; !point; tries++) {
      try {
        point = await client.machine.capture(id, { name: "early" }, { wait: true });
      } catch (error) { // seen of a machine that had only just started: disk-not-whole
        if (tries === 5) throw error;
        await new Promise((resolve) => setTimeout(resolve, 200 * tries));
      }
    }
    await client.point.remove(point);
    note({ early: id, ms: passed({ asked }) });
  }

  /* The region is over. */

  async function finish(round, asked) {
    const client = await control;
    for (let seen = 0; seen < round.work.length;) { // a copy still being started would otherwise be left behind
      seen = round.work.length;
      await Promise.allSettled(round.work);
    }
    const { number, original, steps, made, on } = round, copies = reported(asked.get("copies"));
    for (const copy of copies) copy.on = (await client.machine.get(copy.id)).on;
    const right = isRight(round, copies, asked), elsewhere = copies.filter((copy) => copy.on !== on).length;
    note({
      round: number, right, back_ms: Number(asked.get("back")), merged_ms: Number(asked.get("merged")),
      returned_ms: Number(asked.get("returned")), wrong_words: Number(asked.get("wrong")), elsewhere, steps, original, on, copies,
    });

    // One on another worker can stay as the watch, the others go
    const watch = asked.get("watch") === "1" && round.changes && right &&
      made.find((one) => one.on !== on && copies.some(({ id }) => id === one.id));
    await clearAll(client, number, made.filter((one) => one !== watch));
    if (watch) {
      const { id, on } = watch, nth = (watches.get(original)?.nth ?? 0) + 1;
      await relieve(client, original, { id, on, number, point: round.point, since: performance.now(), regions: 0, nth });
    } else if (round.point) await client.point.remove(round.point);
    round.cleared = true;
  }

  function reported(text) { // what the original says of each copy: `${number}_${machine}@${server}_${secret}_${pid}_${ms}_${ms}`
    return (text ?? "").split(",").filter(Boolean).map((one) => {
      const [, copy, id, host, secret, pid, back, merged] =
        /^(\d+)_(mch_\w+)@([^_]+)_([0-9a-f]+)_(\d+)_(\d+)_(\d+)$/.exec(one) ?? [];
      return { copy: Number(copy), id, host, secret, pid, back: Number(back), merged: Number(merged) };
    });
  }

  // Whether they are the machines that were made for it, each on its worker, and with the memory of the point
  function isRight({ original, wanted, made, on }, copies, asked) {
    const expected = (copy) => {
      const planned = made.find(({ id }) => id === copy.id);
      return planned?.copy === copy.copy && copy.id !== original &&
        copy.secret === asked.get("secret") && copy.pid === asked.get("pid") &&
        copy.on === (planned.on ?? copy.on) && (copy.on === on) === (copy.host === host); // the cluster and the server agree
    };
    return copies.length === wanted && new Set(copies.map(({ id }) => id)).size === wanted &&
      Number(asked.get("wrong")) === 0 && copies.every(expected);
  }

  async function clearAll(client, number, over) {
    const tried = await Promise.allSettled(over.map(({ id }) => clearOne(client, id)));
    const left = over.filter((_, i) => tried[i].status === "rejected").map(({ id }) => id);
    if (!left.length) return;
    // On a worker that is gone, or a cluster that is slow: until they are, they hold memory, and layers of the original's
    note({ round: number, left, why: tried.find(({ status }) => status === "rejected").reason.message });
    insist(async () => (await Promise.all(left.map((id) => cleared(client, id)))).every(Boolean));
  }

  // Between two regions nobody would see the original's server die. So if it wants an heir, one copy on another worker stays when
  // a region is over, with its point, and does no work: `inherit` finds all it needs. It stays for some regions, and an heir
  // made from it does again what came after its own.
  async function relieve(client, original, next) {
    const watch = watches.get(original);
    if (next) watches.set(original, next); else watches.delete(original);
    if (!watch) return;
    const gone = (await cleared(client, watch.id)) && (await client.point.remove(watch.point).then(() => true, () => false));
    if (!gone) insist(() => sweep(original, watch.number));
  }

  // What is left of a round that nobody here keeps: the original's program ended in the middle of it, or this service did.
  async function sweep(original, number, only) {
    const client = await control;
    const left = async () => copiesOf(await client.machine.list(), original, number);
    const these = (await left()).filter(({ id }) => !only || id === only);
    await Promise.allSettled(these.map(({ id }) => clearOne(client, id)));
    const over = !(await left()).length;
    const machines = await client.machine.list();
    const { first, nth } = line(machines.find(({ id }) => id === original) ?? { id: original }, number);
    const needed = heirsOf(machines, first, number).some((one) => line(one, number).nth > nth); // by one that took its place
    if (over && !needed) {
      for (const point of await client.point.list())
        if (point.of === first && point.name === `round ${number}`) await client.point.remove(point);
    }
    if (over) note({ round: number, swept: only ?? "all", original });
    return over;
  }

  /* The program's own server dies. */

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
    let heir, round;
    try {
      const facts = await look(client, caller, original, number), { old, later, point, first, nth } = facts;
      const verdict = await judge(client, facts, seen, now, boot, open);
      if (verdict === USELESS) await sweep(original, number, caller.id);
      if (verdict === ENDED && now - seen.since > endedFor) insist(() => sweep(original, number, caller.id));
      if (verdict !== LOST || !isItsTurn(facts, seen, now)) return;

      const asked = performance.now(), { network, egress, names } = await client.machine.net(original, "eth0");
      const name = `round-${number}-heir-${Math.max(nth, ...later.map((one) => line(one, number).nth)) + 1}-of-${first}`;
      heir = await startFrom(client, point, { network, egress, names }, { name, on: caller.on });
      if (!(await mayGoOn(client, heir, name, facts, seen))) return;
      await stopOld(client, facts);
      round = await writeDown(client, heir, { number, wanted, asked, network, on: caller.on, point });
      note({ round: number, heir: heir.id, name, of: original, lost_on: old.on, on: caller.on, address: round.address });
      // Their workers may be gone for long
      insist(async () => (await Promise.all([old, ...later].map((one) => stopped(client, one)))).every(Boolean));
      await giveCopies(client, round); // until then the old ones are who would ask for the next heir
      insist(() => forget(client, original, point.id));
    } finally {
      if (heir && !round) await clearOne(client, heir.id).catch(() => {}); // if that fails too, alone() sees to it
      if (!round) heirs.delete(key);
    }
  }

  // The cluster as it is now, and what of it matters to this original
  async function look(client, caller, original, number) {
    const [nodes, machines, points] = await Promise.all([client.node.list(), client.machine.list(), client.point.list()]);
    const dead = deadOf(nodes), lives = ({ on }) => on && !dead.has(on);
    const old = machines.find(({ id }) => id === original), its = old && heirOf(old);
    const { first, nth } = line(old ?? { id: original }, number);
    const later = heirsOf(machines, first, number).filter((one) => line(one, number).nth > nth);
    // An heir of another of its regions. Copies of two of them can be left, and each could make one
    const rival = (machine) => {
      const heir = heirOf(machine);
      if (!heir || heir.number === number || !lives(machine)) return false;
      return heir.first === original || (heir.first === its?.first && heir.number === its.number && heir.nth > its.nth);
    };
    // Whether it is decided already that the program is lost: by who made a later heir, or as virtax could not start the last
    // one. "stopped" says nothing of its program then
    const decided = later.length > 0 || old?.calledOff?.doing === "start";
    const point = pointOf(points, first, number);
    return { caller, original, number, machines, dead, lives, old, first, nth, later, rival, decided, point };
  }

  // What is to be made of an original that a copy does not reach
  const LOST = "lost"; // it has to go on in an heir, and nobody has made one yet
  const ENDED = "ended"; // the program has, or was stopped: its copies go, once they have asked for long
  const USELESS = "useless"; // another goes on in its place already: the copy goes
  const WAIT = "wait"; // it may be back, or others see to it
  async function judge(client, facts, seen, now, boot, open) {
    const { caller, original, machines, dead, lives, old, later, rival, decided, point } = facts;
    if (!old) return ENDED;
    // Once an heir of another region goes on, which the old one's being stopped tells, the others are of no use
    if (machines.some(rival)) return old.wanted !== "running" ? USELESS : WAIT;
    // Of two regions the later one's copies act
    const order = (machine) => Number(machine?.labels?.[ORDER] ?? 0), mine = order(machines.find(({ id }) => id === caller.id));
    const isOfLater = (one) => copyOf(one)?.original === original && lives(one) && one.on !== old.on &&
      one.phase === "running" && order(one) > mine;
    if (machines.some(isOfLater)) return dead.has(old.on) ? WAIT : ENDED;
    if (later.some((one) => lives(one) && !one.calledOff)) return WAIT;

    if (!decided) {
      if (old.wanted === "stopped") seen.ended = true;
      if (old.wanted !== "running") return old.wanted === "stopped" ? ENDED : WAIT;
      if (!seen.ended && !dead.has(old.on)) {
        const back = () => { seen.since = now; return WAIT; };
        if (old.phase !== "running" || old.moving || old.arriving) return back(); // it may be
        const is = await bootOf(client, original);
        if (boot && is === boot && open) return back(); // it lives, and is only not listening between two regions
        seen.ended = !boot || is === boot;
        // After a power cut virtax 0.1.19 can start a machine on a disk that is not whole any more (its issue 2009). It never
        // answers
        if (!is && now - seen.since < silentFor) return WAIT;
      }
      if (seen.ended) return ENDED;
    }
    return point ? LOST : ENDED;
  }
  async function bootOf(client, id) { // which start of the machine this is, or nothing if it does not answer
    const signal = AbortSignal.timeout(5000);
    return (await client.machine.fs.readText(id, "/proc/sys/kernel/random/boot_id", { signal }).catch(() => "")).trim();
  }

  // The services beside its copies act one after another, so that they do not undo each other's work
  function isItsTurn({ caller, original, number, machines, lives, old }, seen, now) {
    const could = copiesOf(machines, original, number).filter((one) => lives(one) && one.on !== old.on);
    const turn = could.map(({ id }) => id).sort().indexOf(caller.id);
    seen.due ??= now + turn * turnsEvery;
    return turn >= 0 && now >= seen.due;
  }

  // The heir is made, and stands still. Another may have been made at the same moment, or somebody has stopped the old one
  async function mayGoOn(client, heir, name, { original, number, machines, rival, decided }, seen) {
    const beside = await client.machine.list();
    if (beside.some((one) => one.id !== heir.id && (one.name === name || rival(one)))) {
      seen.due = performance.now() + Math.random() * copiesOf(machines, original, number).length * turnsEvery;
      return false;
    }
    return decided || beside.find(({ id }) => id === original)?.wanted === "running";
  }

  // It runs from the start again, or could. It is stopped for good, before the heir goes on if its worker lives
  async function stopOld(client, { old, dead }) {
    while (!dead.has(old.on) && !(await stopped(client, old))) {
      await sleep(500);
      if (deadOf(await client.node.list()).has(old.on)) break;
    }
  }

  // From here on the heir is the original of this round, and /role lets it go on
  async function writeDown(client, heir, known) {
    const round = {
      ...known, original: heir.id, order: Date.now(), steps: {}, made: [], tries: new Set(), work: [],
      changes: true, ready: Promise.resolve(), taken: true,
    };
    round.address = (await client.machine.net(heir.id, "eth0")).ip;
    rounds.set(`${heir.id} ${round.number}`, round);
    return round;
  }

  async function giveCopies(client, round) {
    const { number, wanted, on } = round, workers = await usable(client, on).catch(() => [on]);
    const failed = (error) => note({ round: number, failed: `place: ${error.message}` });
    for (let copy = 0; copy < wanted; copy++)
      round.work.push(place(round, copy, 0, workers[copy % workers.length]).catch(failed));
    await Promise.all(round.work);
  }

  // All that is left of an original that another has taken the place of: copies of any region, also such as its service was
  // clearing away as it died, which virtax starts again with their server; and points, but for the one that is still needed
  async function forget(client, original, but) {
    const copies = (await client.machine.list()).filter((one) => copyOf(one)?.original === original);
    const points = (await client.point.list())
      .filter((point) => point.of === original && point.id !== but && /^round \d+$/.test(point.name ?? ""));
    const gone = await Promise.all(copies.map(({ id }) => cleared(client, id)));
    await Promise.all(points.map((point) => client.point.remove(point)));
    return gone.every(Boolean);
  }

  // An heir whose round this service has not written down: it began again in between, or never heard that it was made. If it is
  // the only one it runs the region itself, once those before it are stopped; else it goes away.
  async function alone(caller, number) {
    const key = `${caller.id} ${number}`;
    if (settling.has(key)) return;
    settling.add(key);
    try {
      const client = await control, { first, nth } = line(caller, number);
      const [nodes, machines, points] = await Promise.all([client.node.list(), client.machine.list(), client.point.list()]);
      const dead = deadOf(nodes), nthOf = (one) => line(one, number).nth;
      if (!pointOf(points, first, number)) return void settled.add(key); // so it is no heir, whatever its name
      const isAnother = (one) => one.id !== caller.id && nthOf(one) >= nth && one.on && !dead.has(one.on) && !one.calledOff;
      if (heirsOf(machines, first, number).some(isAnother)) return void (await clearOne(client, caller.id));

      const before = machines.filter((one) => one.id === first || (line(one, number).first === first && nthOf(one) < nth));
      const stopIt = ({ id, on }) => stop(client, id).then(() => true, (error) => {
        if (missing(error)) return true;
        if (dead.has(on)) return false;
        throw error;
      });
      const stopAll = async () => (await Promise.all(before.map(stopIt))).every(Boolean);
      if (!(await stopAll())) insist(stopAll);
      settled.add(key);
      for (const { id } of before) insist(() => forget(client, id));
    } finally { settling.delete(key); }
  }

  /* What machines ask. */

  const server = createServer(async (request, response) => {
    const asked = performance.now();
    const url = new URL(request.url, "http://service"), number = Number(url.searchParams.get("round"));
    const say = (body, code = 200) => response.writeHead(code, { connection: "close" }).end(body);
    const failed = (doing) => (error) => note({ round: number, failed: `${doing}: ${error.message}`, code: error.failure?.code });
    const question = { path: url.pathname, given: url.searchParams, number, asked, say, failed };
    try {
      const caller = await runtime.whoIs((request.socket.remoteAddress ?? "").replace(/^::ffff:/, ""));
      if (!caller) return say("not a machine here", 403);
      const copy = copyOf(caller);
      return copy ? answerCopy(caller, copy, question) : await answerProgram(caller, question);
    } catch (error) {
      note({ asked: request.url, failed: error.message });
      if (!response.headersSent) say("failed", 500);
    }
  });

  const wantedIn = (given) => { // how many copies, or nothing if that is no number of them
    const wanted = Number(given.get("copies"));
    return Number.isInteger(wanted) && wanted >= 1 && wanted <= 16 ? wanted : undefined;
  };

  function answerCopy(caller, copy, { path, given, number, say, failed }) {
    if (copy.number !== number || !["/role", "/fork", "/alone", "/heir"].includes(path)) return say("a copy forks nothing", 409);
    if (path === "/fork") return say("yes"); // it can wake in the original's request for the very fork that made it
    if (path === "/role") {
      const round = rounds.get(`${copy.original} ${number}`);
      if (round) round.taken = true;
      return say(`copy ${copy.copy} ${caller.id}@${host}${copy.at ? ` ${copy.at}` : ""}`);
    }
    if (path === "/heir") { // its original wants one, if its server is dead
      const wanted = wantedIn(given);
      if (!wanted) return say("1 to 16 copies", 400);
      inherit(caller, copy.original, number, wanted, given.get("boot"), given.get("open") === "1").catch(failed("heir"));
      return say("yes");
    }
    // /alone: it has not reached its original for long. By then that is gone, or has given its number to another
    if (!sweeping.has(caller.id)) {
      sweeping.add(caller.id);
      const notYet = () => sweeping.delete(caller.id); // it asks again
      sweep(copy.original, number, caller.id)
        .then((over) => { if (!over) notYet(); }, (error) => { notYet(); failed("sweep")(error); });
    }
    return say("yes");
  }

  async function answerProgram(caller, { path, given, number, asked, say, failed }) {
    if (path === "/soon") { // it will fork: is its memory saved once already?
      if (!early.has(caller.id)) {
        const one = {};
        early.set(caller.id, one);
        one.taken = soon(caller.id).catch(failed("early point")).finally(() => (one.over = true));
      }
      return say(early.get(caller.id).over ? "yes" : "no");
    }
    if (!Number.isInteger(number)) return say("no such round", 400);
    const key = `${caller.id} ${number}`, round = rounds.get(key), isHeir = line(caller, number).nth > 0;
    if (path === "/fork") {
      if (round || isHeir) return say("yes");
      const wanted = wantedIn(given);
      if (!wanted) return say("1 to 16 copies", 400);
      const made = {
        number, wanted, original: caller.id, order: Date.now(), asked, steps: {}, made: [], tries: new Set(), work: [],
      };
      rounds.set(key, made); // for good: a request that comes late must not fork again
      made.work.push(fork(made).catch((error) => { made.failed = true; failed("fork")(error); }));
      return say("yes");
    }
    if (!round && isHeir && path === "/role" && !settled.has(key)) { // it woke before its round was written down
      if (![...heirs].some((one) => one.endsWith(` ${number}`))) await alone(caller, number).catch(failed("alone"));
      return say("wait");
    }
    if (!round && path === "/done") sweep(caller.id, number).catch(failed("sweep"));
    if (!round) return say("failed"); // from before this service started: the original does the work itself

    // A point is answered for before the memory is saved. An original that went on by then would be saved as one that had,
    // and every copy would take itself for it. So it waits until a copy has woken, or all of the point is in the pool.
    if (path === "/role") return say(round.failed ? "failed" : round.taken ? "original" : "wait");
    if (path === "/again") { // a copy is lost: another in its place
      const tried = Number(given.get("try")), copy = Number(given.get("number"));
      const isOne = Number.isInteger(copy) && copy >= 0 && copy < round.wanted;
      if (!round.point || !Number.isInteger(tried) || !isOne) return say("no such copy", 400);
      if (!round.finishing && !round.tries.has(`${copy} ${tried}`)) { // asked twice, done once
        if (round.tries.size >= 2 * round.wanted + 2) return say("that is all it may", 409); // tributary.c has given up by then
        round.tries.add(`${copy} ${tried}`);
        round.work.push(again(round, copy, tried).catch(failed("again")));
      }
      return say("yes");
    }
    if (path === "/done") {
      round.finishing ??= finish(round, given).catch(failed("finish"));
      return say(round.changes ? "watch" : "thanks"); // whether one of its copies may be the watch from now on
    }
    if (path === "/cleared") return say(round.cleared ? "yes" : "no");
    return say("no such thing", 404);
  }

  server.listen(port, listen);
  return server;
}

if (process.argv.some((given) => given.startsWith("--worker="))) {
  const { connect, hostServiceRuntime } = await import("virtax");
  const runtime = await hostServiceRuntime();
  serve({ runtime, control: connect(), listen: runtime.listen, port: Number(process.env.TRIBUTARY_PORT ?? 80) });
}
