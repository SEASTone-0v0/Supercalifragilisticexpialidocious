import { ChildProcess } from 'node:child_process'
import { appendFileSync, existsSync, mkdirSync, readFileSync, realpathSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { randomUUID } from 'node:crypto'
import { vi } from 'vitest'

export const probe = fileURLToPath(new URL('./command-probe.mjs', import.meta.url))
export const probeArgs = (mode: string, ...args: string[]) => [probe, mode, ...args]
type SpawnOptions = { file: string; args: string[] }
type SpawnPrototype = ChildProcess & { spawn(options: SpawnOptions): unknown }
type End = { code: number | null; signal: NodeJS.Signals | null; at: string }
export interface ObservedChild {
  child: ChildProcess
  mode: string
  startedAt: string
  readyAt?: string
  exit?: End
  close?: End
  errorCode?: string
  cleanupRequested?: boolean
  done: Promise<End>
}

// Test-only observation at the actual ChildProcess handle; not a replacement Commands.run.
// Every real command in this test file must be our fixed Node probe or the fixed ENOENT path.
export function observeCommands() {
  if (process.env.DSH_BATCH_SYNTHETIC !== '1' || !process.env.DSH_BATCH_FIXTURE_ROOT) throw new Error('Use remediation/windows-batch-01/run-tests.mjs')
  const root = realpathSync(process.env.DSH_BATCH_FIXTURE_ROOT)
  const unknownMarker = join(dirname(root), 'cleanup-unknown.jsonl')
  if (existsSync(unknownMarker)) throw new Error('UNKNOWN cleanup from prior child; no new fixture allowed')
  const dir = join(root, randomUUID())
  mkdirSync(dir)
  const missingProgram = join(dir, 'program')
  const children: ObservedChild[] = []
  const prototype = ChildProcess.prototype as SpawnPrototype
  const original = prototype.spawn
  const spy = vi.spyOn(prototype, 'spawn').mockImplementation(function (this: ChildProcess, options: SpawnOptions) {
    const actualProbe = resolve(options.file) === resolve(process.execPath) && resolve(options.args[1] ?? '') === resolve(probe)
    const missing = options.file === missingProgram
    if (!actualProbe && !missing) throw new Error('Real command outside approved synthetic fixture')
    let resolveClose!: (end: End) => void
    const record: ObservedChild = { child: this, mode: missing ? 'missing' : options.args[2]!, startedAt: new Date().toISOString(), done: new Promise(resolve => { resolveClose = resolve }) }
    children.push(record)
    this.once('error', (error: NodeJS.ErrnoException) => { record.errorCode = error.code })
    this.once('exit', (code, signal) => { record.exit = { code, signal, at: new Date().toISOString() } })
    this.once('close', (code, signal) => { record.close = { code, signal, at: new Date().toISOString() }; resolveClose(record.close) })
    return original.call(this, options)
  })
  const capture = (run: () => Promise<string>) => {
    const count = children.length
    const result = run()
    void result.catch(() => undefined) // the assertion will inspect the same promise after ready
    if (children.length !== count + 1) throw new Error('Expected one real direct ChildProcess')
    return { result, record: children[count]! }
  }
  const closed = async (record: ObservedChild) => {
    let timeout: ReturnType<typeof setTimeout> | undefined
    try {
      return await Promise.race([record.done, new Promise<never>((_, reject) => {
        timeout = setTimeout(() => {
          appendFileSync(unknownMarker, JSON.stringify({ scope: dir, pid: record.child.pid, at: new Date().toISOString(), reason: 'direct-child-close-not-observed' }) + '\n')
          reject(new Error('UNKNOWN: direct child close not observed'))
        }, 3000)
      })])
    } finally { if (timeout) clearTimeout(timeout) }
  }
  const readyPath = () => join(dir, `${randomUUID()}.json`)
  const ready = async (record: ObservedChild, path: string) => {
    const deadline = Date.now() + 3000
    while (Date.now() < deadline) {
      if (record.close) throw new Error('Child closed before ready')
      if (existsSync(path)) {
        const value = JSON.parse(readFileSync(path, 'utf8'))
        if (value.pid !== record.child.pid || value.mode !== record.mode || value.marker !== 'synthetic-ready') throw new Error('Invalid ready identity')
        record.readyAt = new Date().toISOString()
        return
      }
      await new Promise(resolve => setTimeout(resolve, 10))
    }
    throw new Error('Ready not observed before deadline')
  }
  const dispose = async () => {
    const failures: unknown[] = []
    try {
      // Revoke/kill every owned outstanding handle before waiting on any one child.
      for (const record of children) {
        if (!record.close) {
          record.cleanupRequested = true
          try { record.child.kill() } catch (error) {
            failures.push(error)
            appendFileSync(unknownMarker, JSON.stringify({ scope: dir, pid: record.child.pid, at: new Date().toISOString(), reason: 'owned-child-kill-error' }) + '\n')
          }
        }
      }
      const waits = await Promise.allSettled(children.map(closed))
      for (const wait of waits) if (wait.status === 'rejected') failures.push(wait.reason)
    } finally {
      spy.mockRestore()
      appendFileSync(join(dirname(root), 'child-lifecycle.jsonl'), JSON.stringify({ scope: dir, cleanupUnknown: failures.length > 0, children: children.map(({ child, done: _done, ...state }) => ({ pid: child.pid, ...state })) }) + '\n')
    }
    if (failures.length) throw new AggregateError(failures, 'UNKNOWN: owned child cleanup not fully established; stop without retry')
  }
  return { children, missingProgram, capture, closed, readyPath, ready, dispose }
}
