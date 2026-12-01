// Synthetic direct child only. No shell, network, eval, descendants or arbitrary file reads.
import { writeFileSync, realpathSync, renameSync } from 'node:fs'
import { resolve, dirname, relative, isAbsolute } from 'node:path'
const mode = process.argv[2]
if (process.env.DSH_BATCH_SYNTHETIC !== '1') throw new Error('Use the approved synthetic runner')
switch (mode) {
  case 'env':
    process.stdout.write(JSON.stringify({ value: process.env.DSH_BATCH_VALUE ?? null, hasDrop: Object.hasOwn(process.env, 'DSH_BATCH_DROP') }))
    break
  case 'argv':
    process.stdout.write(JSON.stringify(process.argv.slice(3)))
    break
  case 'exit3':
    process.exitCode = 3
    break
  case 'short':
  case 'long': {
    const root = realpathSync(process.env.DSH_BATCH_FIXTURE_ROOT)
    const ready = resolve(process.argv[3] ?? '')
    const parent = realpathSync(dirname(ready))
    const inside = relative(root, parent)
    if (inside === '' || inside.startsWith('..') || isAbsolute(inside) || process.argv[4] !== 'synthetic-ready') throw new Error('Invalid synthetic ready path')
    writeFileSync(`${ready}.pending`, JSON.stringify({ pid: process.pid, mode, marker: 'synthetic-ready' }), { flag: 'wx' })
    renameSync(`${ready}.pending`, ready) // publish a complete handshake, not a partially written JSON file
    setTimeout(() => process.stdout.write('finished\n'), mode === 'short' ? 800 : 8000)
    break
  }
  default:
    throw new Error('Unknown fixed probe mode')
}
