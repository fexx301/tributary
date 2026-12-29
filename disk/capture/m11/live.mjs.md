# M11 · live.mjs

Source from a disposable lab. The drivers use dedicated scratch devices and manage machines on their cluster. The offline replay checks these bytes without running this code.

````javascript
import {connect} from 'virtax'
import {readFileSync as read, writeFileSync as write, appendFileSync, mkdirSync, existsSync} from 'node:fs'
import {randomUUID, createHash} from 'node:crypto'
import {execFileSync} from 'node:child_process'
import assert from 'node:assert/strict'

const sha = b => createHash('sha256').update(b).digest('hex')
const pause = ms => new Promise(r => setTimeout(r, ms))
const VOL_SIZE = 64 << 20
const wait = {wait: true, signal: AbortSignal.timeout(1560000)}

const guestFiles = [
  'device.py',
  'merge.py',
  'stable/__init__.py',
  'stable/layout.py',
  'stable/combiner.py',
  'stable/recorder.py',
  'stable/cli.py',
  'mounted/__init__.py',
  'mounted/branch.py',
  'kernel/__init__.py',
  'kernel/m11/__init__.py',
  'kernel/m11/tools/__init__.py',
  'kernel/m11/tools/codec.py',
  'kernel/m11/tools/collector.py',
  'kernel/m11/tools/controller.py',
  'tributary_stable.ko',
  'guest.py',
  'box',
  'machine/m10/runner.lua',
]

const codeTarXzB64 = execFileSync('tar', ['-cJf', '-', ...guestFiles], {maxBuffer: 8 << 20}).toString('base64')

async function installGuestRuntime(m) {
  for (let i = 0; i < codeTarXzB64.length; i += 20000) {
    const chunk = codeTarXzB64.slice(i, i + 20000)
    const mode = i === 0 ? 'wb' : 'ab'
    const py = `open('/tmp/rt.tar.xz.b64','${mode}').write(b'${chunk}')`
    const r = await client.machine.exec(m, ['python3', '-B', '-c', py], {timeout: 60})
    if (r.code) throw Error('runtime upload failed: ' + Buffer.from(r.errors).toString().slice(-400))
  }
  const unpackPy =
    "import base64, io, os, pathlib, shutil, tarfile; " +
    "raw = base64.b64decode(pathlib.Path('/tmp/rt.tar.xz.b64').read_bytes()); " +
    "dst = pathlib.Path('/opt/tributary'); dst.mkdir(parents=True, exist_ok=True); " +
    "tf = tarfile.open(fileobj=io.BytesIO(raw), mode='r:xz'); " +
    "tf.extractall(dst); " +
    "shutil.copy2(dst/'box', '/box'); os.chmod('/box', 0o755); " +
    "pathlib.Path('/opt/m10').mkdir(parents=True, exist_ok=True); " +
    "shutil.copy2(dst/'machine/m10/runner.lua', '/opt/m10/runner.lua'); " +
    "pathlib.Path('/tmp/rt.tar.xz.b64').unlink(missing_ok=True); " +
    "print('RT_OK')"
  const r = await client.machine.exec(m, ['python3', '-B', '-c', unpackPy], {timeout: 60})
  if (r.code) throw Error('runtime unpack failed: ' + Buffer.from(r.errors).toString().slice(-400))
}

const log = item => {
  const line = JSON.stringify({t: new Date().toISOString(), ...item})
  console.log(line)
  appendFileSync('evidence/events.jsonl', line + '\n')
}

function progress(s) {
  console.log(s)
  execFileSync('sudo', ['-n', 'tee', '/dev/ttyS0'], {input: 'M11LIV ' + s + '\n'})
}

function xz(path) {
  return execFileSync('xz', ['-1', '-c', path], {maxBuffer: 8 << 20})
}

const client = await connect()
const dev = (name, disk) => client.machine.device.block({name, disk})
const createdMachines = []

const ready = async id => {
  const d = await client.disk.get(id)
  assert(d.ready && !d.doubtful)
  return d
}
async function clone(id) {
  const frozen = await ready(id)
  assert(frozen.frozen)
  const d = await client.disk.copy(id, {}, wait)
  assert(d.ready && !d.frozen && !d.doubtful && d.id !== id && d.size === frozen.size)
  return d
}
async function start(spec) {
  const where = spec.on || 'worker-0'
  const m = await client.machine.create({...spec, on: where}, wait)
  assert(m.arrived, 'machine did not arrive: ' + JSON.stringify(m))
  assert.equal(m.arrived.on, where)
  createdMachines.push(m.arrived)
  log({started: spec.name, id: m.arrived.id, worker: m.arrived.on})
  return m.arrived
}
async function stopAndRemove(m) {
  await client.machine.stop(m, {force: true, wait: true, signal: AbortSignal.timeout(12000)}).catch(() => {})
  await client.machine.remove(m).catch(() => {})
}
async function snap(m) {
  const point = await client.machine.capture(m, {}, wait)
  assert(point.ready && !point.failed && !point.doubtful && point.disks.boot)
  log({point: point.id, of: m.id, disks: point.disks})
  return point
}
async function runGuest(m, req, timeoutSec = 240) {
  const p = await client.machine.exec(m, ['python3', '-B', '/opt/tributary/guest.py', JSON.stringify(req)], {timeout: timeoutSec})
  if (p.code) throw Error('guest ' + req.op + ' ' + Buffer.from(p.errors).toString().slice(-1000))
  const lines = Buffer.from(p.output).toString().trim().split('\n').filter(Boolean)
  return JSON.parse(lines[lines.length - 1])
}
async function findDev(m, expectedSize, prior = {}) {
  let all
  for (let i = 0; i < 15; i++) {
    all = (await runGuest(m, {op: 'list'})).devices
    const matches = Object.keys(all).filter(x => all[x] === expectedSize && !(x in prior))
    if (matches.length === 1) return matches[0]
    if (matches.length > 1) break
    await pause(240)
  }
  throw Error(`No unambiguous device of size ${expectedSize}: ${JSON.stringify(all)}`)
}
async function addDev(machine, disk, name, expectedSize) {
  const prior = (await runGuest(machine, {op: 'list'})).devices
  assert((await ready(disk.id)).size === expectedSize)
  await client.machine.addDevice(machine, dev(name, disk))
  const path = await findDev(machine, expectedSize, prior)
  log({attached: name, disk: disk.id, path, size: expectedSize})
  return path
}
async function scratchDev(machine, name, expectedSize) {
  const d = await client.disk.create({size: expectedSize}, wait)
  assert(!d.frozen && !d.from && !d.doubtful && d.size === expectedSize)
  const p = await addDev(machine, d, name, expectedSize)
  const initial = await runGuest(machine, {op: 'inspect', path: p, size: expectedSize})
  log({allocated: d.id, role: name, size: expectedSize, sha256: initial.sha256})
  return [p, initial.sha256]
}
async function depositCandidate(m, filename, caseId) {
  const raw = xz(filename)
  const [path, old] = await scratchDev(m, caseId, VOL_SIZE)
  const hash = sha(read(filename))
  for (let i = 0; i < raw.length; i += 30000) {
    await runGuest(m, {op: 'chunk', index: i, data: raw.subarray(i, i + 30000).toString('base64')})
  }
  const q = await runGuest(m, {op: 'write', path, old, sha: hash, size: VOL_SIZE})
  assert.equal(q.sha, hash)
  const point = await snap(m)
  const diskId = point.disks[caseId]
  assert(diskId, `missing frozen disk ${caseId} in point`)
  log({published: caseId, digest: hash, ready: point.ready, point: point.id, disk: diskId, worker: m.on})
  await client.machine.removeDevice(m, caseId).catch(() => {})
  return {diskId, pointId: point.id, digest: hash}
}
async function fetchDisk(m, id, name, file) {
  const disk = await clone(id)
  const path = await addDev(m, disk, name, VOL_SIZE)
  const got = await runGuest(m, {op: 'export', path, size: VOL_SIZE})
  await client.machine.removeDevice(m, name).catch(() => {})
  const bytes = execFileSync('xz', ['-dc'], {input: Buffer.from(got.data, 'base64'), maxBuffer: 70 << 20})
  assert.equal(bytes.length, VOL_SIZE)
  assert.equal(sha(bytes), got.sha)
  write(file, bytes)
  log({received: name, from: id, worker: m.on, digest: got.sha})
  return got.sha
}

async function main() {
  mkdirSync('evidence/workspaces', {recursive: true})
  mkdirSync('evidence/consumer_logs', {recursive: true})

  const runId = 'tdisk-m11liv'
  const koSha = sha(read('tributary_stable.ko'))
  const baseBytes = read('base.img')
  const baseSha = sha(baseBytes)

  log({
    version: '0.1.21',
    test: 'm11-native-secondary-volume-live',
    run_id: runId,
    driver_ko_sha256: koSha,
    base_image_sha256: baseSha,
  })

  for (let i = 0; i < 90; i++) {
    try {
      if ((await client.node.list()).filter(n => n.kind === 'worker' && n.health === 'alive').length >= 2) break
    } catch {}
    await pause(2000)
  }
  progress('API check complete; both workers alive (no pre-existing machines touched)')

  // Pull stock OCI image (zero custom kernel, zero FUSE!)
  const template = await client.image.oci('docker.io/library/python:3.11-slim-bookworm', {signal: wait.signal})

  // 1. Create clean seed VM on worker-0 (airgapped! NO network needed!)
  const seedBootSrc = await client.disk.copy(template.disk, {}, wait)
  const source = await start({
    name: 'm11-seed',
    on: 'worker-0',
    from: await client.image.oci(seedBootSrc, {signal: wait.signal}),
    cpus: 1,
    memory: 1024 ** 3,
    command: ['sleep'],
    args: ['3600'],
  })
  await installGuestRuntime(source)
  const drvProbe = await runGuest(source, {op: 'probe_driver'})
  assert.equal(drvProbe.ok, true)
  assert.equal(drvProbe.ko_sha256, koSha)
  assert.deepEqual(drvProbe.fuse_processes, [])
  write('evidence/driver_probe.json', JSON.stringify(drvProbe, null, 2) + '\n')
  log({driver_probe: drvProbe})
  progress(`native tributary_stable.ko verified on Virtax guest (${drvProbe.uname_r}, ZERO FUSE)`)

  // Deposit clean UNMOUNTED 64 MiB v1 ancestor scratch volume into seed!
  const [dPath, dOld] = await scratchDev(source, 'data', VOL_SIZE)
  const dXz = xz('base.img')
  for (let i = 0; i < dXz.length; i += 30000) {
    await runGuest(source, {op: 'chunk', index: i, data: dXz.subarray(i, i + 30000).toString('base64')})
  }
  const dW = await runGuest(source, {op: 'write', path: dPath, old: dOld, sha: baseSha, size: VOL_SIZE})
  assert.equal(dW.sha, baseSha)

  const seed = await snap(source)
  assert(seed.disks.boot && seed.disks.data)
  const seedBootDiskId = seed.disks.boot
  await stopAndRemove(source)
  progress(`clean ancestor seed captured (${seed.id})`)

  async function bootFromSeed(name, on, devices = []) {
    const bootDisk = await clone(seedBootDiskId)
    return start({
      name,
      on,
      from: await client.image.oci(bootDisk, {signal: wait.signal}),
      devices,
      cpus: 1,
      memory: 1024 ** 3,
      command: ['sleep'],
      args: ['3600'],
    })
  }

  const writer = await bootFromSeed('m11-writer', 'worker-0')
  const exporter = await bootFromSeed('m11-exporter', 'worker-0')

  const pointMap = {seed_point_id: seed.id, seed_boot_disk_id: seedBootDiskId, workspaces: {}}
  const casesSummary = {}
  const toPublish = []

  // Publish arithmetic_base directly from verified base.img on worker-0
  const pubBase = await depositCandidate(writer, 'base.img', 'arithmetic_base')
  toPublish.push({caseId: 'arithmetic_base', role: 'base', sha: baseSha, diskId: pubBase.diskId, pointId: pubBase.pointId})

  for (const wsName of ['arithmetic', 'unseen', 'conflict', 'cached_write_skew', 'missing_trace', 'mismatch']) {
    const folder = 'trial-' + wsName
    mkdirSync(folder, {recursive: true})

    // Fork TWO independent airgapped Virtax branch VMs on worker-0 (left) and worker-1 (right)!
    const branches = {}
    const branchDev = {}
    const readyUtc = {}
    for (const side of ['left', 'right']) {
      const dataDisk = await clone(seed.disks.data)
      const m = await bootFromSeed(`m11-${wsName.replaceAll('_', '-')}-${side}`, side === 'left' ? 'worker-0' : 'worker-1', [dev('data', dataDisk)])
      branches[side] = m
      branchDev[side] = await findDev(m, VOL_SIZE)
      readyUtc[side] = new Date().toISOString()
      log({parent: seed.id, child: m.id, workspace: wsName, side, worker: m.on, data_path: branchDev[side]})
    }

    let leftScript, rightScript, prewarmScript = null
    let unseenInfo = null, unseenChosenUtc = null, unseenCollisions = []

    if (wsName === 'arithmetic') {
      leftScript = "cat > srv/app/calc.lua <<'EOF'\nreturn function(x, f)\n  return x * f + 1\nend\nEOF\n"
      rightScript = "printf 'input=6\\nfactor=4\\nlabel=arith_right\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'unseen') {
      await pause(50)
      unseenChosenUtc = new Date().toISOString()
      // Randomize filenames strictly AFTER both branches are ready; save all collisions & retries!
      for (let attempt = 1; attempt <= 20; attempt++) {
        const tok = randomUUID().replaceAll('-', '').slice(0, 8)
        const modName = 'scale_' + tok
        const cfgName = 'cfg_' + tok + '.conf'
        const chk = JSON.parse(execFileSync('python3', ['-B', 'stage_merge.py', 'check-unseen', modName, cfgName], {encoding: 'utf8'}))
        if (!chk.ok) {
          unseenCollisions.push({attempt, modName, cfgName, chk})
          continue
        }
        const bias = 3 + (parseInt(tok.slice(0, 2), 16) % 15)
        const factor = 3 + (parseInt(tok.slice(2, 4), 16) % 23)
        const label = 'lbl_' + tok
        unseenInfo = {mod_name: modName, cfg_name: cfgName, bias, factor, label, mod_slot: chk.mod_slot, cfg_slot: chk.cfg_slot, attempts: attempt, collisions: unseenCollisions, obsolete_checked: true}
        leftScript =
          `cat > srv/app/${modName}.lua <<'EOF'\nreturn function(x, f)\n  return x * f + ${bias}\nend\nEOF\n` +
          `printf 'return { module = "%s" }\\n' '${modName}' > srv/app/manifest.lua\n` +
          `rm -f srv/app/obsolete.txt\n`
        rightScript =
          `printf 'input=6\\nfactor=${factor}\\nlabel=${label}\\n' > etc/tributary/${cfgName}\n` +
          `printf 'config_ref=${cfgName}\\n' > etc/tributary/factor.conf\n`
        break
      }
      assert(unseenInfo, 'failed to select non-colliding unseen names')
    } else if (wsName === 'conflict') {
      leftScript = "printf 'input=6\\nfactor=7\\nlabel=left\\n' > etc/tributary/factor.conf\n"
      rightScript = "printf 'input=6\\nfactor=9\\nlabel=right\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'cached_write_skew') {
      // Real cached read-dependency write skew on Virtax!
      leftScript = "cat app/duty_b.txt >/dev/null && v=$(cat app/duty_b.txt) && if [ \"$v\" = 1 ]; then printf '0\\n' > app/duty_a.txt; fi\n"
      rightScript = "cat app/duty_a.txt >/dev/null && v=$(cat app/duty_a.txt) && if [ \"$v\" = 1 ]; then printf '0\\n' > app/duty_b.txt; fi\n"
    } else if (wsName === 'missing_trace') {
      leftScript = "cat > srv/app/calc.lua <<'EOF'\nreturn function(x, f)\n  return x * f + 5\nend\nEOF\n"
      rightScript = "printf 'input=6\\nfactor=3\\nlabel=missing_tr\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'mismatch') {
      leftScript = "cat > srv/app/calc.lua <<'EOF'\nreturn function(x, f)\n  assert(f > 0, 'positive factor required')\n  return x * f\nend\nEOF\n"
      rightScript = "printf 'input=6\\nfactor=0\\nlabel=zero\\n' > etc/tributary/factor.conf\n"
    }

    const tok = randomUUID().replaceAll('-', '').slice(0, 8)
    const caseManifest = {
      profile: 'stable-blocks-tracked-v1',
      lineage: `${runId}-${wsName}-${tok}`,
      points: {base: seed.id, left: `pt_${wsName}_L_${tok}`, right: `pt_${wsName}_R_${tok}`},
      parents: {left: seed.id, right: seed.id},
      size: VOL_SIZE,
      block_size: 4096,
      base_sha256: baseSha,
      immutable_blocks: [[0, 16]],
    }
    write(`${folder}/manifest.json`, JSON.stringify(caseManifest, null, 2))

    const brRes = {}
    const brPts = {}
    await Promise.all(['left', 'right'].map(async side => {
      const r = await runGuest(branches[side], {
        op: 'run_native_branch',
        side,
        data_path: branchDev[side],
        manifest: caseManifest,
        mode: 'cached',
        prewarm_script: prewarmScript,
        script: side === 'left' ? leftScript : rightScript,
      })
      assert.deepEqual(r.fuse_processes, [], 'FUSE process detected in native branch!')
      const pt = await snap(branches[side])
      assert(pt.disks.data)
      brRes[side] = r
      brPts[side] = pt
      write(`${folder}/${side}.receipt.json`, JSON.stringify(r.receipt))
      write(`${folder}/${side}.block_io.json`, JSON.stringify(r.block_io))
      log({
        sealed_native_branch: wsName, side, point: pt.id, worker: branches[side].on,
        image_sha256: r.image_sha256, mountinfo: r.mountinfo,
      })
      await stopAndRemove(branches[side])
    }))

    const wsPm = {}
    for (const side of ['left', 'right']) {
      wsPm[side] = {
        worker: side === 'left' ? 'worker-0' : 'worker-1',
        machine_id: branches[side].id,
        point_id: brPts[side].id,
        parent_point_id: seed.id,
        disk_id: brPts[side].disks.data,
        image_sha256: brRes[side].image_sha256,
        ready_utc: readyUtc[side],
      }
    }
    if (unseenChosenUtc) wsPm.unseen_chosen_utc = unseenChosenUtc
    pointMap.workspaces[wsName] = wsPm

    for (const side of ['left', 'right']) {
      const h = await fetchDisk(exporter, brPts[side].disks.data, `${wsName}_${side}`, `${folder}/${side}.img`)
      assert.equal(h, brRes[side].image_sha256)
    }

    // Isolated format-blind merge helper on ctl (ZERO edit scripts!)
    const mergeArgs = ['stage_merge.py', 'merge-case', wsName, 'base.img', folder, `evidence/workspaces/${wsName}`]
    if (wsName === 'missing_trace') mergeArgs.push('--drop-right-receipt')
    const mergeOut = JSON.parse(execFileSync('python3', ['-B', ...mergeArgs], {encoding: 'utf8'}))

    if (wsName === 'conflict' || wsName === 'cached_write_skew' || wsName === 'missing_trace') {
      assert.equal(mergeOut.storage_verdict, 'refused', `${wsName} MUST be refused!`)
      casesSummary[wsName] = {
        storage_verdict: 'refused',
        promotion_verdict: 'not_promoted',
        published_disk_id: null,
        reason: mergeOut.reason,
        comparisons: mergeOut.comparisons,
        ...(wsName === 'cached_write_skew' ? {expected_refusal_substr: 'writes', expected_conflict_block: 7488} : {}),
      }
      progress(`${wsName} refused cleanly (${mergeOut.reason}); NO candidate published`)
      continue
    }

    assert.equal(mergeOut.storage_verdict, 'accepted')
    if (wsName === 'arithmetic') {
      const pubL = await depositCandidate(writer, `${folder}/left.img`, 'arithmetic_left')
      const pubR = await depositCandidate(writer, `${folder}/right.img`, 'arithmetic_right')
      const pubM = await depositCandidate(writer, `${folder}/merged.img`, 'arithmetic_merged')
      toPublish.push({caseId: 'arithmetic_left', role: 'left', sha: mergeOut.left_sha256, diskId: pubL.diskId, pointId: pubL.pointId})
      toPublish.push({caseId: 'arithmetic_right', role: 'right', sha: mergeOut.right_sha256, diskId: pubR.diskId, pointId: pubR.pointId})
      toPublish.push({caseId: 'arithmetic_merged', role: 'merged', sha: mergeOut.merged_sha256, diskId: pubM.diskId, pointId: pubM.pointId})
      progress('arithmetic (base/left/right/merged) published on worker-0')
    } else if (wsName === 'unseen') {
      const pubU = await depositCandidate(writer, `${folder}/merged.img`, 'unseen_merged')
      toPublish.push({caseId: 'unseen_merged', role: 'merged', sha: mergeOut.merged_sha256, diskId: pubU.diskId, pointId: pubU.pointId, oracleInputs: unseenInfo})
      progress(`unseen_merged (${unseenInfo.mod_name}, retries=${unseenInfo.attempts - 1}) published on worker-0`)
    } else if (wsName === 'mismatch') {
      const pubMis = await depositCandidate(writer, `${folder}/merged.img`, 'mismatch_merged')
      toPublish.push({caseId: 'mismatch_merged', role: 'merged', sha: mergeOut.merged_sha256, diskId: pubMis.diskId, pointId: pubMis.pointId})
      progress('mismatch_merged published in quarantine on worker-0')
    }
  }

  write('evidence/point_map.json', JSON.stringify(pointMap, null, 2) + '\n')
  await stopAndRemove(exporter)
  await stopAndRemove(writer)
  progress('WRITER_READY worker-0')

  // Wait for Mac watcher to STOP worker-0 and deliver exact TERMINATED-<instance_id> receipt!
  let receipt
  for (let i = 0; i < 180; i++) {
    const r = await fetch('http://169.254.169.254/computeMetadata/v1/instance/attributes/stopped-worker', {
      headers: {'Metadata-Flavor': 'Google'},
      signal: AbortSignal.timeout(4000),
    }).catch(() => null)
    if (r?.ok) {
      receipt = await r.text()
      break
    }
    await pause(3000)
  }
  assert(receipt && receipt.startsWith('TERMINATED-'), 'missing TERMINATED receipt')
  const w0InstanceId = receipt.slice('TERMINATED-'.length)

  let dead = false
  for (let i = 0; i < 60; i++) {
    dead = (await client.node.list()).some(n => n.name === 'worker-0' && n.health === 'dead')
    if (dead) break
    await pause(2500)
  }
  log({event: 'worker_down', worker: 'worker-0', dead, receipt})
  assert(dead, 'worker-0 not reported dead by Virtax')
  progress('worker-0 confirmed dead; verifying frozen candidates on worker-1')

  // Independent readback SHA-256 verification of all 6 frozen candidates off-worker BEFORE consumers launch!
  const preBootHashes = {}
  const diskcheck = await bootFromSeed('m11-diskcheck', 'worker-1')
  for (const item of toPublish) {
    const d = await clone(item.diskId)
    const p = await addDev(diskcheck, d, 'chk_' + item.caseId, VOL_SIZE)
    const insp = await runGuest(diskcheck, {op: 'inspect', path: p, size: VOL_SIZE})
    await client.machine.removeDevice(diskcheck, 'chk_' + item.caseId).catch(() => {})
    assert.equal(insp.sha256, item.sha, `pre-boot readback mismatch on ${item.caseId}`)
    preBootHashes[item.caseId] = insp.sha256
    log({pre_boot_verified: item.caseId, worker: 'worker-1', from_disk: item.diskId, sha256: insp.sha256})
  }
  await stopAndRemove(diskcheck)
  progress('all 6 candidates verified on worker-1; starting 6 fresh native-secondary consumers')

  let activePromotedCase = null
  let activePromotedSha = null

  for (const item of toPublish) {
    const dataClone = await clone(item.diskId)
    const startedUtc = new Date().toISOString()
    const m = await bootFromSeed('cons-' + item.caseId.replaceAll('_', '-'), 'worker-1', [dev('data', dataClone)])
    const dataPath = await findDev(m, VOL_SIZE)
    const obs = await runGuest(m, {op: 'consume_native_ro', data_path: dataPath})
    write(`evidence/consumer_logs/${item.caseId}.json`, JSON.stringify(obs, null, 2) + '\n')
    await stopAndRemove(m)

    assert.equal(obs.fs_type, 'tributary_stable')
    assert.equal(obs.ro_enforced, true)
    assert.deepEqual(obs.fuse_processes, [])
    assert.equal(obs.raw_device_sha256, item.sha)

    let promo = 'control'
    if (item.caseId === 'arithmetic_base') assert.equal(obs.app_result, 12)
    else if (item.caseId === 'arithmetic_left') assert.equal(obs.app_result, 13)
    else if (item.caseId === 'arithmetic_right') assert.equal(obs.app_result, 24)
    else if (item.caseId === 'arithmetic_merged') {
      assert.equal(obs.app_ok, true)
      assert.equal(obs.app_result, 25)
      promo = 'promoted'
      activePromotedCase = item.caseId
      activePromotedSha = item.sha
    } else if (item.caseId === 'unseen_merged') {
      const exp = 6 * item.oracleInputs.factor + item.oracleInputs.bias
      assert.equal(obs.app_ok, true)
      assert.equal(obs.app_result, exp)
      assert.equal(obs.app_detail.module, item.oracleInputs.mod_name)
      assert.equal(obs.app_detail.config_file, item.oracleInputs.cfg_name)
      assert.equal(obs.app_detail.obsolete_absent, true)
      promo = 'promoted'
      activePromotedCase = item.caseId
      activePromotedSha = item.sha
    } else if (item.caseId === 'mismatch_merged') {
      assert.equal(obs.app_ok, false)
      assert.equal(obs.exit_status, 3)
      assert(obs.app_error.includes('positive factor required'))
      promo = 'quarantined'
      // Keep activePromotedCase/Sha at unseen_merged!
    }

    casesSummary[item.caseId] = {
      role: item.role,
      image_sha256: item.sha,
      published_disk_id: item.diskId,
      promotion_verdict: promo,
      ...(item.oracleInputs ? {oracle_inputs: item.oracleInputs} : {}),
      consumer: {
        provider: {
          machine_id: m.id,
          worker: m.on,
          started_utc: startedUtc,
          cloned_from_disk_id: item.diskId,
          data_disk_id: dataClone.id,
          pre_boot_verified_sha256: preBootHashes[item.caseId],
        },
        observation: obs,
      },
    }
    log({
      consumer_verified: item.caseId,
      machine_id: m.id,
      boot_id: obs.boot_id,
      app_ok: obs.app_ok,
      app_result: obs.app_result,
      promotion_verdict: promo,
    })
    progress(`consumer ${item.caseId} verified on worker-1 (${promo}, result=${obs.app_result}, boot_id=${obs.boot_id.slice(0, 8)})`)
  }

  const srcDigests = {}
  for (const rel of [
    'tributary_stable.ko', 'device.py', 'merge.py', 'stable/layout.py', 'stable/combiner.py',
    'kernel/m11/tools/codec.py', 'kernel/m11/tools/controller.py', 'guest.py', 'stage_merge.py', 'live.mjs',
  ]) {
    if (existsSync(rel)) srcDigests[rel] = sha(read(rel))
  }

  const summary = {
    milestone: 'M11-live-virtax',
    execution_mode: 'live_virtax_native_secondary',
    claim_scope: 'native_secondary_volume',
    run_id: runId,
    virtax_version: '0.1.21',
    guest_type: 'stock_oci_python_3.11_slim_bookworm',
    kernel_source: `virtax-0.1.21 stock guest KVM kernel (Linux ${drvProbe.uname_r} ${drvProbe.uname_m}, no custom kernel)`,
    filesystem_type: 'tributary_stable',
    driver_ko_sha256: koSha,
    fuse_in_data_path: false,
    base_image_sha256: baseSha,
    writer_worker_instance_id: w0InstanceId,
    writer_stop_receipt: receipt,
    topology: {
      controller_instance: `${runId}-ctl (10.26.0.201)`,
      publisher_worker: 'worker-0',
      consumer_worker: 'worker-1',
      storage_host: `${runId}-ctl NVMe/TCP (nqn.2026-12.tributary:m11liv, remained online throughout)`,
    },
    source_digests: srcDigests,
    active_promoted_case: activePromotedCase,
    active_promoted_sha256: activePromotedSha,
    cases: casesSummary,
    false_refusals: 0,
    silent_mismatches: 0,
    gate_passed: true,
  }
  write('summary.json', JSON.stringify(summary, null, 2) + '\n')
  progress('M11.5 live Virtax native secondary-volume proof COMPLETE')
}

try {
  await main()
  process.exit(0)
} catch (e) {
  const safe = String(e.stack ?? e.message).replaceAll(process.env.VIRTAX_API_KEY || '__NONE__', '[redacted]').slice(0, 1400)
  log({error: safe, code: e.failure?.code})
  process.exit(1)
}
````
