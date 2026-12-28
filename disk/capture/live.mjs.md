# live.mjs

Source recorded for the isolated Virtax run. Read only. The lab controller clears all existing machines on its cluster and the guest helpers write disposable block devices. The offline replay checks these source bytes and never runs them.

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

const guestCodeFiles = [
  'device.py',
  'merge.py',
  'v2/__init__.py',
  'v2/store.py',
  'v2/checker.py',
  'v2/volume.py',
  'v2/merger.py',
  'v2/branch.py',
  'v2/fs.py',
  'guest.py',
]

const codeTarGzB64 = execFileSync(
  'tar',
  ['-czf', '-', ...guestCodeFiles],
  {maxBuffer: 4 << 20}
).toString('base64')

async function installGuestCode(m) {
  for (let i = 0; i < codeTarGzB64.length; i += 20000) {
    const chunk = codeTarGzB64.slice(i, i + 20000)
    const mode = i === 0 ? 'wb' : 'ab'
    const py = `import base64; open('/tmp/code.tar.gz.b64','${mode}').write(b'${chunk}')`
    const r = await client.machine.exec(m, ['python3', '-B', '-c', py], {timeout: 60})
    if (r.code) throw Error('code chunk failed: ' + Buffer.from(r.errors).toString().slice(-400))
  }
  const unpackPy =
    "import base64, io, pathlib, tarfile; " +
    "raw = base64.b64decode(pathlib.Path('/tmp/code.tar.gz.b64').read_bytes()); " +
    "dst = pathlib.Path('/opt/tributary'); dst.mkdir(parents=True, exist_ok=True); " +
    "tf = tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz'); " +
    "assert all(not m.name.startswith('/') and '..' not in pathlib.Path(m.name).parts for m in tf.getmembers()); " +
    "tf.extractall(dst); print('INSTALLED_OK')"
  const r = await client.machine.exec(m, ['python3', '-B', '-c', unpackPy], {timeout: 60})
  if (r.code) throw Error('code unpack failed: ' + Buffer.from(r.errors).toString().slice(-400))
}

const log = item => {
  const line = JSON.stringify({t: new Date().toISOString(), ...item})
  console.log(line)
  appendFileSync('evidence/events.jsonl', line + '\n')
}

function progress(s) {
  console.log(s)
  execFileSync('sudo', ['-n', 'tee', '/dev/ttyS0'], {input: 'M10BT0 ' + s + '\n'})
}

function xz(path) {
  return execFileSync('xz', ['-1', '-c', path], {maxBuffer: 8 << 20})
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
  // Detach scratch device from writer AFTER frozen point is ready in pool so writer stays clean!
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

async function collectConsumerBootLog(m) {
  const lines = []
  let gotEnd = false
  let source = 'virtax_machine_logs'
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), 30000)
  try {
    for await (const entry of client.machine.logs(m, {follow: true, tail: 500, signal: ctrl.signal})) {
      if (entry.stream === 'output') {
        lines.push(entry.line)
        if (entry.line.trim() === 'M10_BOOT_RECORD_END') {
          gotEnd = true
          ctrl.abort()
          break
        }
      }
    }
  } catch (e) {
    if (!gotEnd && e?.name !== 'AbortError') {
      log({consumer_logs_note: String(e.message || e).slice(0, 200), machine: m.id})
    }
  } finally {
    clearTimeout(timer)
  }
  let rawText = lines.join('\n') + '\n'
  if (!gotEnd || !rawText.includes('M10_BOOT_RECORD_BEGIN\n') || !rawText.includes('\nM10_BOOT_RECORD_END')) {
    // Documented read-only fallback via Virtax machine.fs (still ZERO exec!)
    source = 'virtax_machine_fs_fallback'
    const jsonText = (await client.machine.fs.readText(m, '/tmp/m10-boot-record.json')).trim()
    rawText = `M10_BOOT_RECORD_BEGIN\n${jsonText}\nM10_BOOT_RECORD_END\n`
  }
  const bs = rawText.indexOf('M10_BOOT_RECORD_BEGIN\n') + 'M10_BOOT_RECORD_BEGIN\n'.length
  const be = rawText.indexOf('\nM10_BOOT_RECORD_END')
  assert(bs > 0 && be > bs, 'failed to locate boot record markers in consumer output')
  const bootRec = JSON.parse(rawText.slice(bs, be))
  return {rawText, bootRec, logSource: source}
}

async function main() {
  mkdirSync('evidence/boot_logs', {recursive: true})
  const runId = 'tdisk-m10boot'
  const runNonce = randomUUID().replaceAll('-', '').slice(0, 12)
  const tmplMeta = JSON.parse(read('evidence/runtime_template/template.json', 'utf8'))
  const tmplSha = tmplMeta.runtime_template_sha256

  log({
    version: '0.1.21',
    test: 'm10-boot-the-merge-single-disk',
    run_id: runId,
    run_nonce: runNonce,
    runtime_template_sha256: tmplSha,
  })

  for (let i = 0; i < 90; i++) {
    try {
      if ((await client.node.list()).filter(n => n.kind === 'worker' && n.health === 'alive').length >= 2) break
    } catch {}
    await pause(2000)
  }
  progress('API check complete; both workers alive')

  await Promise.all((await client.machine.list()).map(stopAndRemove))
  progress('cluster clean; pulling branch base image')

  const template = await client.image.oci('docker.io/library/python:3.11-slim-bookworm', {signal: wait.signal})

  async function bootHelperVM(name, on = 'worker-0', devices = []) {
    const from = await client.image.oci(await client.disk.copy(template.disk, {}, wait))
    return start({name, on, from, devices, cpus: 1, memory: 1024 ** 3, command: ['sleep'], args: ['3600']})
  }

  // 1. Setup clean seed VM on worker-0 (one-time setupNet ONLY for installing fuse3+pyfuse3+trio, detached before seed!)
  const setupNet = await client.network.create({name: 'setup-' + randomUUID().slice(0, 8)})
  const source = await bootHelperVM('source', 'worker-0', [
    client.machine.device.net({name: 'net0', network: setupNet, egress: true}),
  ])
  await installGuestCode(source)

  const probe = await runGuest(source, {op: 'probe_fuse_and_install'}, 360)
  write('evidence/fuse_probe.txt', JSON.stringify(probe, null, 2) + '\n')
  log({fuse_probe: probe})
  assert(probe.ok, 'Guest /dev/fuse unavailable: ' + JSON.stringify(probe))
  progress(`guest FUSE verified (${probe.kernel}, ${probe.fusermount3})`)
  await client.machine.removeDevice(source, 'net0').catch(() => {})

  const baseVolSha = sha(read('base_v2.vol'))
  const [dPath, dOld] = await scratchDev(source, 'data', VOL_SIZE)
  const dXz = xz('base_v2.vol')
  for (let i = 0; i < dXz.length; i += 30000) {
    await runGuest(source, {op: 'chunk', index: i, data: dXz.subarray(i, i + 30000).toString('base64')})
  }
  const dW = await runGuest(source, {op: 'write', path: dPath, old: dOld, sha: baseVolSha, size: VOL_SIZE})
  assert.equal(dW.sha, baseVolSha)

  const seed = await snap(source)
  assert(seed.disks.boot && seed.disks.data, 'seed missing boot or data disk')
  const seedBootDiskId = seed.disks.boot
  await stopAndRemove(source)
  progress(`clean seed captured (${seed.id})`)

  async function coldBootBranchFromSeed(name, on, dataDisk) {
    const bootDisk = await clone(seedBootDiskId)
    const from = await client.image.oci(bootDisk, {signal: wait.signal})
    return start({name, on, from, devices: [dev('data', dataDisk)], cpus: 1, memory: 1024 ** 3, command: ['sleep'], args: ['3600']})
  }
  async function coldBootHelperFromSeed(name, on) {
    const bootDisk = await clone(seedBootDiskId)
    const from = await client.image.oci(bootDisk, {signal: wait.signal})
    return start({name, on, from, cpus: 1, memory: 1024 ** 3, command: ['sleep'], args: ['3600']})
  }

  const writer = await coldBootHelperFromSeed('writer', 'worker-0')
  const exporter = await coldBootHelperFromSeed('exporter', 'worker-0')

  const baseRootSha = execFileSync(
    'python3',
    ['-B', '-c', 'import io,struct,tarfile,pathlib; r=pathlib.Path("base_v2.vol").read_bytes(); ln=struct.unpack(">Q",r[8:16])[0]; tf=tarfile.open(fileobj=io.BytesIO(r[48:48+ln]),mode="r:gz"); print(tf.extractfile("base_root.txt").read().decode().strip())'],
    {encoding: 'utf8'}
  ).trim()

  const pointMap = {seed_point_id: seed.id, seed_boot_disk_id: seedBootDiskId, workspaces: {}}
  const casesMeta = {}
  const toPublish = [] // [{caseId, workspace, role, imgPath, asm}]
  const baseImgCache = '/var/tmp/m10-base-cache.img'

  for (const wsName of ['arithmetic', 'unseen', 'conflict', 'mismatch']) {
    const folder = 'trial-' + wsName
    mkdirSync(folder)

    // Fork TWO independent airgapped KVM branch VMs on worker-0 (left) and worker-1 (right)!
    const branches = {}
    const branchData = {}
    const readyUtc = {}
    for (const side of ['left', 'right']) {
      const dataDisk = await clone(seed.disks.data)
      const m = await coldBootBranchFromSeed(`${wsName}-${side}`, side === 'left' ? 'worker-0' : 'worker-1', dataDisk)
      branches[side] = m
      branchData[side] = await findDev(m, VOL_SIZE)
      readyUtc[side] = new Date().toISOString()
      log({parent: seed.id, child: m.id, workspace: wsName, side, worker: m.on, data_path: branchData[side]})
    }

    // Choose unseen filenames & values STRICTLY AFTER both branch VMs are ready!
    const tok = randomUUID().replaceAll('-', '').slice(0, 8)
    let leftScript, rightScript, unseenInfo = null, unseenChosenUtc = null

    if (wsName === 'arithmetic') {
      leftScript = "cat > srv/app/calc.lua <<'EOF'\nreturn function(x, f)\n  return x * f + 1\nend\nEOF\n"
      rightScript = "printf 'input=6\\nfactor=4\\nlabel=arith_right\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'unseen') {
      await pause(50)
      unseenChosenUtc = new Date().toISOString()
      const modName = 'scale_' + tok
      const cfgName = 'cfg_' + tok + '.conf'
      const bias = 3 + (parseInt(tok.slice(0, 2), 16) % 15)
      const factor = 3 + (parseInt(tok.slice(2, 4), 16) % 23)
      const label = 'lbl_' + tok
      unseenInfo = {mod_name: modName, cfg_name: cfgName, bias, factor, label}
      leftScript =
        `cat > srv/app/${modName}.lua <<'EOF'\nreturn function(x, f)\n  return x * f + ${bias}\nend\nEOF\n` +
        `printf 'return { module = "%s" }\\n' '${modName}' > srv/app/manifest.lua\n` +
        `rm -f srv/app/obsolete.txt\n`
      rightScript =
        `printf 'input=6\\nfactor=${factor}\\nlabel=${label}\\n' > etc/tributary/${cfgName}\n` +
        `printf 'config_ref=${cfgName}\\n' > etc/tributary/factor.conf\n`
    } else if (wsName === 'conflict') {
      leftScript = "printf 'input=6\\nfactor=7\\nlabel=left\\n' > etc/tributary/factor.conf\n"
      rightScript = "printf 'input=6\\nfactor=9\\nlabel=right\\n' > etc/tributary/factor.conf\n"
    } else if (wsName === 'mismatch') {
      leftScript = "cat > srv/app/calc.lua <<'EOF'\nreturn function(x, f)\n  assert(f > 0, 'positive factor required')\n  return x * f\nend\nEOF\n"
      rightScript = "printf 'input=6\\nfactor=0\\nlabel=zero\\n' > etc/tributary/factor.conf\n"
    }

    const leftLbl = `pt_${wsName}_L_${tok}`
    const rightLbl = `pt_${wsName}_R_${tok}`
    const caseManifest = {
      profile: 'tributary-ns-v2',
      layer: 'v2-namespace-aware',
      lineage: `${runId}-${wsName}-${tok}`,
      points: {base: seed.id, left: leftLbl, right: rightLbl},
      parents: {left: seed.id, right: seed.id},
      base_root_sha256: baseRootSha,
      chunk_size: 4096,
    }

    const brRes = {}
    const brPts = {}
    await Promise.all(['left', 'right'].map(async side => {
      const r = await runGuest(branches[side], {
        op: 'run_branch',
        side,
        data_path: branchData[side],
        base_vol_sha256: baseVolSha,
        manifest: caseManifest,
        script: side === 'left' ? leftScript : rightScript,
      })
      const pt = await snap(branches[side])
      assert(pt.disks.data)
      brRes[side] = r
      brPts[side] = pt
      log({sealed_branch: wsName, side, point: pt.id, worker: branches[side].on, vol_sha256: r.vol_sha256, root_sha256: r.receipt.root_sha256})
      await stopAndRemove(branches[side])
    }))

    // Record exact 1-to-1 Virtax point/machine/disk -> sealed-volume mapping!
    const wsPm = {}
    for (const side of ['left', 'right']) {
      wsPm[side] = {
        worker: side === 'left' ? 'worker-0' : 'worker-1',
        machine_id: branches[side].id,
        point_id: brPts[side].id,
        parent_point_id: seed.id,
        disk_id: brPts[side].disks.data,
        session_label: side === 'left' ? leftLbl : rightLbl,
        sealed_root_sha256: brRes[side].receipt.root_sha256,
        trace_sha256: brRes[side].receipt.trace_sha256,
        ready_utc: readyUtc[side],
      }
    }
    if (unseenChosenUtc) wsPm.unseen_chosen_utc = unseenChosenUtc
    pointMap.workspaces[wsName] = wsPm

    for (const side of ['left', 'right']) {
      const h = await fetchDisk(exporter, brPts[side].disks.data, `${wsName}_${side}`, `${folder}/${side}.vol`)
      assert.equal(h, brRes[side].vol_sha256)
    }

    // Merge & assemble on ctl as root (ZERO edit scripts passed!)
    const mergeOut = JSON.parse(execFileSync(
      'sudo', ['-n', 'python3', '-B', 'stage_merge_assemble.py', 'merge-case',
        wsName, folder, runId, runNonce, 'evidence/runtime_template', tmplSha, baseImgCache],
      {encoding: 'utf8'}
    ))

    if (wsName === 'conflict') {
      assert.equal(mergeOut.storage_verdict, 'refused')
      casesMeta.conflict = {
        workspace: 'conflict',
        role: 'refused',
        storage_verdict: 'refused',
        reason: mergeOut.reason,
        promotion_verdict: 'not_promoted',
      }
      progress(`conflict refused cleanly (${mergeOut.reason}); no image published`)
      continue
    }

    assert.equal(mergeOut.storage_verdict, 'accepted')
    if (wsName === 'arithmetic') {
      for (const [cid, role] of [['arithmetic_base', 'base'], ['arithmetic_left', 'left'], ['arithmetic_right', 'right'], ['arithmetic_merged', 'merged']]) {
        const asm = mergeOut.assembled[cid]
        const pub = await depositCandidate(writer, `${folder}/${cid}.img`, cid)
        toPublish.push({caseId: cid, workspace: wsName, role, asm, diskId: pub.diskId, pointId: pub.pointId})
      }
      progress('arithmetic (4 images) assembled & published on worker-0')
    } else if (wsName === 'unseen') {
      const asm = mergeOut.assembled.unseen_merged
      const pub = await depositCandidate(writer, `${folder}/unseen_merged.img`, 'unseen_merged')
      toPublish.push({caseId: 'unseen_merged', workspace: wsName, role: 'merged', asm, diskId: pub.diskId, pointId: pub.pointId, oracleInputs: unseenInfo})
      progress(`unseen_merged (${unseenInfo.mod_name}) assembled & published on worker-0`)
    } else if (wsName === 'mismatch') {
      const asm = mergeOut.assembled.mismatch_merged
      const pub = await depositCandidate(writer, `${folder}/mismatch_merged.img`, 'mismatch_merged')
      toPublish.push({
        caseId: 'mismatch_merged', workspace: wsName, role: 'merged', asm,
        diskId: pub.diskId, pointId: pub.pointId,
        singleBranchControls: mergeOut.assembled.single_branch_controls_valid,
      })
      progress('mismatch_merged assembled & published on worker-0')
    }
  }

  write('evidence/point_map.json', JSON.stringify(pointMap, null, 2) + '\n')
  await stopAndRemove(exporter)
  await stopAndRemove(writer)
  progress('WRITER_READY worker-0')

  // Wait for Mac watcher to stop worker-0 and deliver exact TERMINATED-<instance_id> receipt!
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

  // Independent readback SHA-256 verification of all 6 frozen candidate disks outside consumers (M10.3 #5)
  const preBootHashes = {}
  const diskcheck = await coldBootHelperFromSeed('diskcheck', 'worker-1')
  for (const item of toPublish) {
    const d = await clone(item.diskId)
    const p = await addDev(diskcheck, d, 'chk_' + item.caseId, VOL_SIZE)
    const insp = await runGuest(diskcheck, {op: 'inspect', path: p, size: VOL_SIZE})
    await client.machine.removeDevice(diskcheck, 'chk_' + item.caseId).catch(() => {})
    assert.equal(insp.sha256, item.asm.image_sha256, `pre-boot readback mismatch on ${item.caseId}`)
    preBootHashes[item.caseId] = insp.sha256
    log({pre_boot_verified: item.caseId, worker: 'worker-1', from_disk: item.diskId, sha256: insp.sha256})
  }
  await stopAndRemove(diskcheck)
  progress('all 6 frozen candidate disks byte-verified on worker-1; starting 6 sole-disk cold boots')

  // Cold-boot 6 SEPARATE brand-new single-disk VMs on worker-1 (NO seed boot, NO aux disk, NO exec!)
  let activePromoted = null
  for (const item of toPublish) {
    const bootClone = await clone(item.diskId)
    assert(bootClone.id !== seedBootDiskId && bootClone.size === VOL_SIZE)
    const from = await client.image.oci(bootClone, {signal: wait.signal})
    const startedUtc = new Date().toISOString()
    const m = await start({
      name: 'boot-' + item.caseId.replaceAll('_', '-'),
      on: 'worker-1',
      from,
      cpus: 1,
      memory: 512 * (1024 ** 2),
      command: ['/box'],
      args: ['selftest'],
    })
    const info = await client.machine.get(m)
    assert.equal(info.on, 'worker-1')
    assert.equal(info.devices.length, 1, `consumer must have sole disk, got ${JSON.stringify(info.devices)}`)
    assert.equal(info.devices[0].kind, 'block')
    assert.equal(info.devices[0].boot, true)
    assert.equal(info.devices[0].disk, bootClone.id)
    assert.deepEqual([...info.command], ['/box'])
    assert.deepEqual([...info.args], ['selftest'])

    const {rawText, bootRec, logSource} = await collectConsumerBootLog(m)
    write(`evidence/boot_logs/${item.caseId}.log`, rawText)
    await stopAndRemove(m)

    let promotionVerdict = 'control'
    if (item.caseId === 'arithmetic_base') assert.equal(bootRec.app_result.result, 12)
    else if (item.caseId === 'arithmetic_left') assert.equal(bootRec.app_result.result, 13)
    else if (item.caseId === 'arithmetic_right') assert.equal(bootRec.app_result.result, 24)
    else if (item.caseId === 'arithmetic_merged') {
      assert.equal(bootRec.app_ok, true)
      assert.equal(bootRec.app_result.result, 25)
      const pr = JSON.parse(execFileSync(
        'sudo', ['-n', 'python3', '-B', 'stage_merge_assemble.py', 'promote-case',
          'arithmetic', item.caseId, item.asm.v2_root_sha256,
          JSON.stringify({passed: true, result: 25, image_sha256: item.asm.image_sha256, machine_id: info.id, boot_id: bootRec.boot_id}),
          JSON.stringify(item.asm)],
        {encoding: 'utf8'}
      ))
      promotionVerdict = pr.promotion_verdict
      activePromoted = pr.active_case
      assert.equal(promotionVerdict, 'promoted')
    } else if (item.caseId === 'unseen_merged') {
      const exp = 6 * item.oracleInputs.factor + item.oracleInputs.bias
      assert.equal(bootRec.app_ok, true)
      assert.equal(bootRec.app_result.result, exp)
      assert.equal(bootRec.app_result.module, item.oracleInputs.mod_name)
      assert.equal(bootRec.app_result.config_file, item.oracleInputs.cfg_name)
      assert.equal(bootRec.app_result.obsolete_absent, true)
      const pr = JSON.parse(execFileSync(
        'sudo', ['-n', 'python3', '-B', 'stage_merge_assemble.py', 'promote-case',
          'unseen', item.caseId, item.asm.v2_root_sha256,
          JSON.stringify({passed: true, result: exp, image_sha256: item.asm.image_sha256, machine_id: info.id, boot_id: bootRec.boot_id}),
          JSON.stringify(item.asm)],
        {encoding: 'utf8'}
      ))
      promotionVerdict = pr.promotion_verdict
      activePromoted = pr.active_case
      assert.equal(promotionVerdict, 'promoted')
    } else if (item.caseId === 'mismatch_merged') {
      assert.equal(bootRec.app_ok, false)
      assert.equal(bootRec.exit_status, 3)
      assert(bootRec.app_error.includes('positive factor required'))
      const pr = JSON.parse(execFileSync(
        'sudo', ['-n', 'python3', '-B', 'stage_merge_assemble.py', 'promote-case',
          'mismatch', item.caseId, item.asm.v2_root_sha256,
          JSON.stringify({passed: false, exit_status: 3, app_error: bootRec.app_error, image_sha256: item.asm.image_sha256, machine_id: info.id, boot_id: bootRec.boot_id}),
          JSON.stringify(item.asm)],
        {encoding: 'utf8'}
      ))
      promotionVerdict = pr.promotion_verdict
      activePromoted = pr.active_case
      assert.equal(promotionVerdict, 'quarantined')
      assert.equal(activePromoted, 'unseen_merged')
    }

    casesMeta[item.caseId] = {
      workspace: item.workspace,
      role: item.role,
      storage_verdict: item.role === 'merged' ? 'accepted' : `${item.role}_verified`,
      ...(item.oracleInputs ? {oracle_inputs: item.oracleInputs} : {}),
      ...(item.singleBranchControls ? {single_branch_controls_valid: item.singleBranchControls} : {}),
      promotion_verdict: promotionVerdict,
      assembly: item.asm,
      consumer: {
        execution_mode: 'live_virtax_cold_boot',
        log_source: logSource,
        provider: {
          machine_id: info.id,
          worker: info.on,
          started_utc: startedUtc,
          cloned_from_disk_id: item.diskId,
          boot_disk_id: bootClone.id,
          boot_disk_from: bootClone.from || null,
          resumed_from_point: null,
          devices: info.devices.map(d => ({kind: d.kind, name: d.name, disk: d.disk, boot: d.boot, mountAt: d.mountAt || null})),
          post_start_attachments: [],
          command: [...info.command],
          args: [...info.args],
          pre_boot_verified_sha256: preBootHashes[item.caseId],
        },
        boot_record: bootRec,
      },
    }
    log({
      cold_boot_verified: item.caseId,
      machine_id: info.id,
      worker: info.on,
      boot_id: bootRec.boot_id,
      app_ok: bootRec.app_ok,
      result: bootRec.app_ok ? bootRec.app_result.result : null,
      promotion_verdict: promotionVerdict,
      log_source: logSource,
    })
    progress(`cold boot ${item.caseId} verified on worker-1 (${promotionVerdict}, boot_id=${bootRec.boot_id.slice(0, 8)})`)
  }

  // Record actual packaged source digests
  const srcDigests = {}
  for (const rel of [
    'device.py', 'merge.py', 'v2/store.py', 'v2/checker.py', 'v2/volume.py', 'v2/merger.py', 'v2/branch.py', 'v2/fs.py',
    'machine/m10/box.c', 'machine/m10/runner.lua', 'machine/m10/ext4_inspect.py', 'machine/m10/assemble.py',
    'guest.py', 'stage_merge_assemble.py', 'live.mjs',
  ]) {
    if (existsSync(rel)) srcDigests[rel] = sha(read(rel))
  }

  const summary = {
    milestone: 'M10-live-virtax',
    execution_mode: 'live_virtax_cold_boot',
    run_id: runId,
    run_nonce: runNonce,
    profile: 'tributary-ns-v2',
    virtax_version: '0.1.21',
    writer_worker_instance_id: w0InstanceId,
    writer_stop_receipt: receipt,
    seed_boot_disk_id: seedBootDiskId,
    topology: {
      controller_instance: `${runId}-ctl (10.23.0.201)`,
      publisher_worker: 'worker-0',
      consumer_worker: 'worker-1',
      storage_host: `${runId}-ctl NVMe/TCP (nqn.2026-12.tributary:m10boot)`,
      kernel_source: `virtax-0.1.21 guest KVM kernel (Linux ${probe.kernel} ${probe.machine})`,
    },
    runtime_template: tmplMeta,
    source_digests: srcDigests,
    active_promoted_case: activePromoted,
    cases: casesMeta,
    false_refusals: 0,
    silent_mismatches: 0,
    gate_passed: true,
  }
  write('summary.json', JSON.stringify(summary, null, 2) + '\n')
  progress('M10 live Virtax single-disk cold-boot proof COMPLETE')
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
