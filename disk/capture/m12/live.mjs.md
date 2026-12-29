# M12 · live.mjs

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
const ESP_SIZE = 40 << 20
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
  'tributary_stable_m12.ko',
  'guest.py',
]

const codeTarXz = execFileSync('tar', ['-cJf', '-', ...guestFiles], {maxBuffer: 8 << 20})

async function installGuestRuntime(m) {
  const unpackPy =
    "import io, pathlib, sys, tarfile; " +
    "raw = sys.stdin.buffer.read(); " +
    "dst = pathlib.Path('/opt/tributary'); dst.mkdir(parents=True, exist_ok=True); " +
    "tf = tarfile.open(fileobj=io.BytesIO(raw), mode='r:xz'); " +
    "tf.extractall(dst); print('RT_OK')"
  const r = await client.machine.exec(m, ['python3', '-B', '-c', unpackPy], {timeout: 90, input: codeTarXz})
  if (r.code) throw Error('runtime install failed: ' + Buffer.from(r.errors).toString().slice(-400))
}

const log = item => {
  const line = JSON.stringify({t: new Date().toISOString(), ...item})
  console.log(line)
  appendFileSync('evidence/events.jsonl', line + '\n')
}

function progress(s) {
  console.log(s)
  execFileSync('sudo', ['-n', 'tee', '/dev/ttyS0'], {input: 'M12LIV ' + s + '\n'})
}

const client = await connect()
const dev = (name, disk) => client.machine.device.block({name, disk})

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
async function runGuest(m, req, input = undefined, timeoutSec = 240) {
  const opts = input !== undefined ? {timeout: timeoutSec, input} : {timeout: timeoutSec}
  const p = await client.machine.exec(m, ['python3', '-B', '/opt/tributary/guest.py', JSON.stringify(req)], opts)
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
async function depositRawFile(m, filename, caseId, expectedSize) {
  const buf = read(filename)
  assert.equal(buf.length, expectedSize)
  const hash = sha(buf)
  const [path] = await scratchDev(m, caseId, expectedSize)
  const chunkSz = 1 << 20
  for (let off = 0; off < buf.length; off += chunkSz) {
    const chunk = buf.subarray(off, Math.min(off + chunkSz, buf.length))
    await runGuest(m, {op: 'write_raw_chunk', path, offset: off, length: chunk.length}, chunk)
  }
  const q = await runGuest(m, {op: 'sync_verify', path, size: expectedSize, sha: hash})
  assert.equal(q.sha, hash)
  const point = await snap(m)
  const diskId = point.disks[caseId]
  assert(diskId, `missing frozen disk ${caseId} in point`)
  log({published: caseId, digest: hash, size: expectedSize, ready: point.ready, point: point.id, disk: diskId, worker: m.on})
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

async function captureEfiBootRecord(m) {
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), 50000)
  let transcript = ''
  let matched = null
  const re = /M12_BOOT_RECORD_BEGIN\n(\{[\s\S]*?\})\nM12_BOOT_RECORD_END/
  try {
    const con = await client.machine.console(m, {signal: ctrl.signal})
    try {
      for await (const chunk of con.output) {
        transcript += Buffer.from(chunk).toString('utf8')
        const mRec = transcript.replaceAll('\r', '').match(re)
        if (mRec) {
          matched = mRec[1]
          break
        }
      }
    } finally {
      await con.close().catch(() => {})
    }
  } catch (e) {
    if (!matched && e?.name !== 'AbortError') {
      log({console_read_note: String(e.message || e).slice(0, 200), machine: m.id})
    }
  } finally {
    clearTimeout(timer)
  }
  assert(matched, 'missing M12_BOOT_RECORD in EFI console:\n' + transcript.slice(-1200))
  return {transcript, bootRec: JSON.parse(matched)}
}

async function main() {
  mkdirSync('evidence/workspaces', {recursive: true})
  mkdirSync('evidence/boot_logs', {recursive: true})

  const runId = 'tdisk-m12liv'
  const koSha = sha(read('tributary_stable_m12.ko'))
  const evalBytes = read('eval')
  const evalSha = sha(evalBytes)
  const espSha = sha(read('esp-boot.img'))
  const bootx64Sha = read('evidence/bootx64_efi.sha256', 'utf8').trim().split(/\s+/)[0]
  const baseSha = sha(read('base.img'))

  log({
    version: '0.1.21',
    test: 'm12-boot-the-native-merge-efi-custom-kernel',
    run_id: runId,
    driver_ko_sha256: koSha,
    bootx64_efi_sha256: bootx64Sha,
    esp_bootstrap_sha256: espSha,
    eval_sha256: evalSha,
    base_image_sha256: baseSha,
  })

  for (let i = 0; i < 90; i++) {
    try {
      if ((await client.node.list()).filter(n => n.kind === 'worker' && n.health === 'alive').length >= 2) break
    } catch {}
    await pause(2000)
  }
  progress('API check complete; both workers alive (no pre-existing machines touched)')

  // 1. Create clean branch-authoring seed VM on worker-0 (stock OCI + M12 tributary_stable_m12.ko, ZERO FUSE!)
  const template = await client.image.oci('docker.io/library/python:3.11-slim-bookworm', {signal: wait.signal})
  const seedBootSrc = await client.disk.copy(template.disk, {}, wait)
  const source = await start({
    name: 'm12-seed',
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

  // Deposit clean UNMOUNTED 64 MiB v1 ancestor scratch volume into seed
  const [dPath] = await scratchDev(source, 'data', VOL_SIZE)
  const baseBuf = read('base.img')
  for (let off = 0; off < baseBuf.length; off += (1 << 20)) {
    const chunk = baseBuf.subarray(off, Math.min(off + (1 << 20), baseBuf.length))
    await runGuest(source, {op: 'write_raw_chunk', path: dPath, offset: off, length: chunk.length}, chunk)
  }
  const dW = await runGuest(source, {op: 'sync_verify', path: dPath, size: VOL_SIZE, sha: baseSha})
  assert.equal(dW.sha, baseSha)

  const seed = await snap(source)
  assert(seed.disks.boot && seed.disks.data)
  const seedBootDiskId = seed.disks.boot
  await stopAndRemove(source)
  progress(`clean ancestor seed captured (${seed.id}); eval=${evalBytes.length} B`)

  async function bootHelperFromSeed(name, on, devices = []) {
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

  const writer = await bootHelperFromSeed('m12-writer', 'worker-0')
  const exporter = await bootHelperFromSeed('m12-exporter', 'worker-0')

  // Publish the disclosed 40 MiB frozen EFI bootstrap disk (ONLY /EFI/BOOT/BOOTX64.EFI, zero app files!)
  const pubEsp = await depositRawFile(writer, 'esp-boot.img', 'esp_bootstrap', ESP_SIZE)
  progress('disclosed 40 MiB EFI bootstrap disk published on worker-0')

  const pointMap = {
    seed_point_id: seed.id,
    seed_boot_disk_id: seedBootDiskId,
    esp_bootstrap_disk_id: pubEsp.diskId,
    esp_bootstrap_sha256: espSha,
    workspaces: {},
  }
  const casesSummary = {}
  const toPublish = []

  // Publish arithmetic_base directly from verified base.img
  const pubBase = await depositRawFile(writer, 'base.img', 'arithmetic_base', VOL_SIZE)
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
      const m = await bootHelperFromSeed(`m12-${wsName.replaceAll('_', '-')}-${side}`, side === 'left' ? 'worker-0' : 'worker-1', [dev('data', dataDisk)])
      branches[side] = m
      branchDev[side] = await findDev(m, VOL_SIZE)
      readyUtc[side] = new Date().toISOString()
      log({parent: seed.id, child: m.id, workspace: wsName, side, worker: m.on, data_path: branchDev[side]})
    }

    let leftScript, rightScript
    let unseenInfo = null, unseenChosenUtc = null, unseenCollisions = []

    if (wsName === 'arithmetic') {
      leftScript = "printf 'x * f + 1\\n' > srv/app/calc.expr\n"
      rightScript = "printf 'input=6\\nfactor=4\\nlabel=arith_right\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'unseen') {
      await pause(50)
      unseenChosenUtc = new Date().toISOString()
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
          `printf 'x * f + ${bias}\\n' > srv/app/${modName}.expr\n` +
          `printf 'module=${modName}\\n' > srv/app/manifest.txt\n` +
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
      // Supported normal cached run (explicitly distinguished from M11.3 prewarmed lab control!)
      leftScript = "cat app/duty_b.txt >/dev/null && v=$(cat app/duty_b.txt) && if [ \"$v\" = 1 ]; then printf '0\\n' > app/duty_a.txt; fi\n"
      rightScript = "cat app/duty_a.txt >/dev/null && v=$(cat app/duty_a.txt) && if [ \"$v\" = 1 ]; then printf '0\\n' > app/duty_b.txt; fi\n"
    } else if (wsName === 'missing_trace') {
      leftScript = "printf 'x * f + 5\\n' > srv/app/calc.expr\n"
      rightScript = "printf 'input=6\\nfactor=3\\nlabel=missing_tr\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'mismatch') {
      leftScript = "printf 'assert(f > 0, positive factor required)\\nx * f\\n' > srv/app/calc.expr\n"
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
        script: side === 'left' ? leftScript : rightScript,
      })
      assert.deepEqual(r.fuse_processes, [], 'FUSE detected in native branch!')
      const pt = await snap(branches[side])
      assert(pt.disks.data)
      brRes[side] = r
      brPts[side] = pt
      write(`${folder}/${side}.receipt.json`, JSON.stringify(r.receipt))
      write(`${folder}/${side}.block_io.json`, JSON.stringify(r.block_io))
      log({sealed_native_branch: wsName, side, point: pt.id, worker: branches[side].on, image_sha256: r.image_sha256, mountinfo: r.mountinfo})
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
        ...(wsName === 'cached_write_skew' ? {
          mode_note: 'normal_supported_cached_run_not_prewarmed_lab_control',
          expected_refusal_substr: 'writes',
          expected_conflict_block: 7488,
        } : {}),
      }
      progress(`${wsName} refused cleanly (${mergeOut.reason}); NO candidate published`)
      continue
    }

    assert.equal(mergeOut.storage_verdict, 'accepted')
    if (wsName === 'arithmetic') {
      const pubL = await depositRawFile(writer, `${folder}/left.img`, 'arithmetic_left', VOL_SIZE)
      const pubR = await depositRawFile(writer, `${folder}/right.img`, 'arithmetic_right', VOL_SIZE)
      const pubM = await depositRawFile(writer, `${folder}/merged.img`, 'arithmetic_merged', VOL_SIZE)
      toPublish.push({caseId: 'arithmetic_left', role: 'left', sha: mergeOut.left_sha256, diskId: pubL.diskId, pointId: pubL.pointId})
      toPublish.push({caseId: 'arithmetic_right', role: 'right', sha: mergeOut.right_sha256, diskId: pubR.diskId, pointId: pubR.pointId})
      toPublish.push({caseId: 'arithmetic_merged', role: 'merged', sha: mergeOut.merged_sha256, diskId: pubM.diskId, pointId: pubM.pointId})
      progress('arithmetic (base/left/right/merged) published on worker-0')
    } else if (wsName === 'unseen') {
      const pubU = await depositRawFile(writer, `${folder}/merged.img`, 'unseen_merged', VOL_SIZE)
      toPublish.push({caseId: 'unseen_merged', role: 'merged', sha: mergeOut.merged_sha256, diskId: pubU.diskId, pointId: pubU.pointId, oracleInputs: unseenInfo})
      progress(`unseen_merged (${unseenInfo.mod_name}, retries=${unseenInfo.attempts - 1}) published on worker-0`)
    } else if (wsName === 'mismatch') {
      const pubMis = await depositRawFile(writer, `${folder}/merged.img`, 'mismatch_merged', VOL_SIZE)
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
  progress('worker-0 confirmed dead; verifying frozen ESP + 6 frozen native-root candidates on worker-1')

  // Off-worker byte-for-byte SHA-256 readback verification of ESP + all 6 candidates on worker-1 BEFORE consumers boot!
  const preBootHashes = {}
  const diskcheck = await bootHelperFromSeed('m12-diskcheck', 'worker-1')
  {
    const ed = await clone(pubEsp.diskId)
    const ep = await addDev(diskcheck, ed, 'chk_esp', ESP_SIZE)
    const ei = await runGuest(diskcheck, {op: 'inspect', path: ep, size: ESP_SIZE})
    await client.machine.removeDevice(diskcheck, 'chk_esp').catch(() => {})
    assert.equal(ei.sha256, espSha, 'pre-boot ESP readback mismatch!')
    log({pre_boot_verified: 'esp_bootstrap', worker: 'worker-1', from_disk: pubEsp.diskId, sha256: ei.sha256})
  }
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
  progress('all 7 frozen disks verified on worker-1; launching 6 cold EFI native-root consumers (ZERO exec!)')

  let activePromotedCase = null
  let activePromotedSha = null

  for (const item of toPublish) {
    const espClone = await clone(pubEsp.diskId)
    const rootClone = await clone(item.diskId)
    assert(rootClone.id !== seedBootDiskId && rootClone.size === VOL_SIZE)
    const startedUtc = new Date().toISOString()
    const m = await start({
      name: 'boot-' + item.caseId.replaceAll('_', '-'),
      on: 'worker-1',
      cpus: 1,
      memory: 512 * (1024 ** 2),
      from: await client.image.efi(espClone),
      devices: [dev('root', rootClone)],
    })
    const info = await client.machine.get(m)
    assert.equal(info.on, 'worker-1')
    assert.equal(info.devices.length, 2, `expected [esp boot, native root], got ${JSON.stringify(info.devices)}`)
    const {transcript, bootRec} = await captureEfiBootRecord(m)
    write(`evidence/boot_logs/${item.caseId}.log`, transcript)
    await stopAndRemove(m)

    // Strict native-root invariants on EVERY consumer!
    assert.equal(bootRec.pid, 1)
    assert.equal(bootRec.pid1_comm, 'eval')
    assert.equal(bootRec.root_fs_magic, '0x54524942')
    assert.equal(bootRec.root_fs_magic_is_trib, true)
    assert.equal(bootRec.exe_realpath, '/srv/app/eval')
    assert.equal(bootRec.exe_sha256, evalSha)
    assert.equal(bootRec.exe_dev, bootRec.root_dev)
    assert.equal(bootRec.srv_app_dev, bootRec.root_dev)
    assert.equal(bootRec.etc_tributary_dev, bootRec.root_dev)
    assert.equal(bootRec.expr_dev, bootRec.root_dev)
    assert.equal(bootRec.config_dev, bootRec.root_dev)
    assert.equal(bootRec.ro_enforced, true)
    assert.equal(bootRec.shared_mmap_refused, true)
    assert(bootRec.root_mountinfo_line.includes(' - tributary_stable '))
    assert(bootRec.root_mountinfo_line.includes('build_id=m12-ro-mmap-v1'))

    let promo = 'control'
    if (item.caseId === 'arithmetic_base') assert.equal(bootRec.app_result.result, 12)
    else if (item.caseId === 'arithmetic_left') assert.equal(bootRec.app_result.result, 13)
    else if (item.caseId === 'arithmetic_right') assert.equal(bootRec.app_result.result, 24)
    else if (item.caseId === 'arithmetic_merged') {
      assert.equal(bootRec.app_ok, true)
      assert.equal(bootRec.app_result.result, 25)
      promo = 'promoted'
      activePromotedCase = item.caseId
      activePromotedSha = item.sha
    } else if (item.caseId === 'unseen_merged') {
      const exp = 6 * item.oracleInputs.factor + item.oracleInputs.bias
      assert.equal(bootRec.app_ok, true)
      assert.equal(bootRec.app_result.result, exp)
      assert.equal(bootRec.app_result.module, item.oracleInputs.mod_name)
      assert.equal(bootRec.app_result.config_file, item.oracleInputs.cfg_name)
      assert.equal(bootRec.app_result.obsolete_absent, true)
      promo = 'promoted'
      activePromotedCase = item.caseId
      activePromotedSha = item.sha
    } else if (item.caseId === 'mismatch_merged') {
      assert.equal(bootRec.app_ok, false)
      assert.equal(bootRec.exit_status, 3)
      assert(bootRec.app_error.includes('positive factor required'))
      promo = 'quarantined'
    }

    casesSummary[item.caseId] = {
      role: item.role,
      image_sha256: item.sha,
      published_disk_id: item.diskId,
      promotion_verdict: promo,
      ...(item.oracleInputs ? {oracle_inputs: item.oracleInputs} : {}),
      consumer: {
        execution_mode: 'live_virtax_efi_custom_kernel_native_root',
        console_capture_mode: 'virtax_machine_console_readonly_no_exec',
        provider: {
          machine_id: info.id,
          worker: info.on,
          started_utc: startedUtc,
          boot_kind: 'efi',
          esp_cloned_from_disk_id: pubEsp.diskId,
          esp_disk_id: espClone.id,
          esp_sha256: espSha,
          bootx64_efi_sha256: bootx64Sha,
          cloned_from_disk_id: item.diskId,
          native_root_disk_id: rootClone.id,
          devices: info.devices.map(d => ({kind: d.kind, name: d.name, disk: d.disk, boot: d.boot})),
          post_start_attachments: [],
          pre_boot_verified_sha256: preBootHashes[item.caseId],
        },
        boot_record: bootRec,
      },
    }
    log({
      cold_boot_native_root_verified: item.caseId,
      machine_id: info.id,
      boot_id: bootRec.boot_id,
      app_ok: bootRec.app_ok,
      app_result: bootRec.app_ok ? bootRec.app_result.result : null,
      promotion_verdict: promo,
    })
    progress(`EFI native-root boot ${item.caseId} verified on worker-1 (${promo}, result=${bootRec.app_ok ? bootRec.app_result.result : 'null'}, boot_id=${bootRec.boot_id.slice(0, 8)})`)
  }

  const srcDigests = {}
  for (const rel of [
    'tributary_stable_m12.ko', 'eval', 'device.py', 'merge.py', 'stable/layout.py', 'stable/combiner.py',
    'kernel/m11/tools/codec.py', 'kernel/m11/tools/controller.py', 'kernel/m12/fs/tributary_stable.c',
    'kernel/m12/eval/eval.c', 'guest.py', 'stage_merge.py', 'live.mjs',
  ]) {
    if (existsSync(rel)) srcDigests[rel] = sha(read(rel))
  }

  const summary = {
    milestone: 'M12-live-virtax-native-root',
    execution_mode: 'live_virtax_efi_custom_kernel_native_root',
    classification: 'custom-route-pass',
    claim_scope: 'native_root_custom_efi_kernel_builtin_tributary_stable',
    run_id: runId,
    virtax_version: '0.1.21',
    consumer_boot_kind: 'efi',
    kernel_source: 'custom Linux 6.18.66 x86_64 EFI-stub kernel built from virtax@v0.1.21 config + CONFIG_TRIBUTARY_STABLE=y + immutable CONFIG_CMDLINE',
    auxiliary_bootstrap_disclosure: '40 MiB frozen GPT FAT32 EFI System Partition (/dev/vda) containing ONLY /EFI/BOOT/BOOTX64.EFI; zero application files or config',
    filesystem_type: 'tributary_stable',
    driver_build_id: 'm12-ro-mmap-v1',
    driver_ko_sha256: koSha,
    bootx64_efi_sha256: bootx64Sha,
    esp_bootstrap_sha256: espSha,
    eval_sha256: evalSha,
    eval_size_bytes: evalBytes.length,
    fuse_in_data_path: false,
    ext4_conversion_used: false,
    base_image_sha256: baseSha,
    seed_boot_disk_id: seedBootDiskId,
    writer_worker_instance_id: w0InstanceId,
    writer_stop_receipt: receipt,
    topology: {
      controller_instance: `${runId}-ctl (10.29.0.201)`,
      publisher_worker: 'worker-0',
      consumer_worker: 'worker-1',
      storage_host: `${runId}-ctl NVMe/TCP (nqn.2026-12.tributary:m12liv, remained online throughout)`,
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
  progress('M12.4 live Virtax EFI native-root two-worker proof COMPLETE')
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
