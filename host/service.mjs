// The host service: forks the machine that asks. A machine is known by the address its packets come from, which its worker
// vouches for, so no machine holds a key and none can fork another. Each worker runs one, and each knows only the machines
// beside it: a copy learns its number from its own name, on whichever worker it woke, and answers the original directly.
import { createServer } from "node:http";
import { hostname } from "node:os";

const COPY = /^round-(\d+)-copy-(\d+)-of-(mch_\w+)$/;

export function serve({ runtime, control, listen, port = 80, log = console.log, host = hostname() }) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork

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
    await Promise.all(Array.from({ length: wanted }, async (_, copy) => {
      const on = workers.length ? workers[(from + copy) % workers.length] : undefined;
      const disk = await client.disk.copy(round.point.disks.boot, {}, { wait: true });
      const machine = await client.machine.create({
        name: `round-${number}-copy-${copy}-of-${original}`, from: await client.image.point(round.point, { disk }),
        devices: [client.machine.device.net({ name: "eth0", network })], ...(on && { on }),
      });
      round.made.push({ id: machine.id, copy, on });
    }));
    at("copies placed");
    round.placed = true;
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
    await Promise.all(made.map(async ({ id }) => {
      await client.machine.stop(id, { force: true, wait: true });
      await client.machine.remove(id, { disks: "all" });
    }));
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
