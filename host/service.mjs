// The host service: forks the machine that asks. A machine is known by the address its packets come from, which the
// worker vouches for, so no machine holds a key and none can fork another.
import { createServer } from "node:http";

export function serve({ runtime, control, listen, port = 80, log = console.log }) {
  const rounds = new Map(); // `${original's id} ${round}` -> what is known of that fork
  const copies = new Map(); // a copy's id -> { of: its round, number }

  async function fork(round) {
    const client = await control;
    const { original, wanted } = round;
    const at = (what) => (round.steps[what] = Math.round(performance.now() - round.asked));
    const { network } = await client.machine.net(original, "eth0");
    round.point = await client.machine.capture(original, { name: `round ${round.number}` }, { wait: true });
    at("point ready");
    await Promise.all(Array.from({ length: wanted }, async (_, number) => {
      const disk = await client.disk.copy(round.point.disks.boot, {}, { wait: true });
      const from = await client.image.point(round.point, { disk });
      const devices = [client.machine.device.net({ name: "eth0", network })];
      const machine = await client.machine.create({ name: `round-${round.number}-copy-${number}`, from, devices });
      copies.set(machine.id, { of: round, number });
      round.made.push(machine.id);
    }));
    at("copies placed");
  }

  async function clear(round) {
    const client = await control;
    await Promise.all(round.made.map(async (id) => {
      await client.machine.stop(id, { force: true, wait: true });
      await client.machine.remove(id, { disks: "all" });
      copies.delete(id);
    }));
    await client.point.remove(round.point);
    round.cleared = true;
  }

  function finish(round) {
    const { reports, steps, wanted, number, original } = round;
    const parent = reports.find((report) => report.number === -1);
    const back = reports.filter((report) => report.number !== -1);
    const same = (list) => new Set(list).size;
    const right = back.length === wanted && same(back.map((r) => r.machine)) === wanted &&
      back.map((r) => r.number).sort((a, b) => a - b).every((n, i) => n === i) &&
      back.every((r) => r.secret === parent.secret && r.pid === parent.pid && r.machine !== original && r.asked === r.number) &&
      parent.machine === original;
    log(JSON.stringify({ round: number, right, back_ms: Math.max(...back.map((r) => r.ms)), each_ms: back.map((r) => r.ms), steps, original, secret: parent.secret, reports }));
    clear(round).catch((error) => log(JSON.stringify({ round: number, failed: `clearing: ${error.message}` })));
  }

  const server = createServer(async (request, response) => {
    const arrived = performance.now();
    const url = new URL(request.url, "http://service");
    const number = Number(url.searchParams.get("round"));
    const say = (body, code = 200) => response.writeHead(code, { connection: "close" }).end(body);
    try {
      const caller = await runtime.whoIs((request.socket.remoteAddress ?? "").replace(/^::ffff:/, ""));
      if (!caller) return say("not a machine here", 403);
      const copy = copies.get(caller.id);
      const round = copy?.of ?? rounds.get(`${caller.id} ${number}`);
      if (url.pathname === "/fork") {
        if (copy) return say("a copy forks nothing", 409);
        if (!round) {
          const wanted = Number(url.searchParams.get("copies"));
          if (!(Number.isInteger(wanted) && wanted >= 1 && wanted <= 16)) return say("1 to 16 copies", 400);
          const made = { number, wanted, original: caller.id, asked: arrived, steps: {}, made: [], reports: [] };
          rounds.set(`${caller.id} ${number}`, made);
          fork(made).catch((error) => log(JSON.stringify({ round: number, failed: error.message, code: error.failure?.code })));
        }
        return say("yes");
      }
      if (!round) return say("not known yet", 404);
      if (url.pathname === "/role") {
        if (copy) return say(`copy ${copy.number}`);
        return round.reports.length === round.wanted ? say("original") : say("wait");
      }
      if (url.pathname === "/report") {
        if (!round.reports.some((report) => report.machine === caller.id)) {
          round.reports.push({
            machine: caller.id, number: Number(url.searchParams.get("number")), asked: copy?.number ?? -1,
            secret: url.searchParams.get("secret"), pid: url.searchParams.get("pid"), ms: Math.round(arrived - round.asked),
          });
          if (round.reports.length === round.wanted + 1) finish(round);
        }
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
