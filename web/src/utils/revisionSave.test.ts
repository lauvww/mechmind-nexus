import { describe, expect, it } from 'vitest'
import { RevisionSaveQueue } from './revisionSave'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

describe('RevisionSaveQueue', () => {
  it('does not let an older save completion mark newer edits as saved', async () => {
    const queue = new RevisionSaveQueue()
    queue.markDirty()
    const first = deferred<boolean>()
    const calls: number[] = []
    const save = async () => {
      calls.push(queue.pendingRevision)
      if (calls.length === 1) return first.promise
      return true
    }
    const flush = queue.flush(save)
    await Promise.resolve()
    queue.markDirty()
    expect(queue.hasUnsaved()).toBe(true)
    first.resolve(true)
    await expect(flush).resolves.toBe(true)
    expect(calls).toEqual([1, 2])
    expect(queue.hasUnsaved()).toBe(false)
    expect(queue.savedRevision).toBe(2)
  })

  it('keeps unsaved revision after failure so retry saves the latest snapshot', async () => {
    const queue = new RevisionSaveQueue()
    queue.markDirty()
    await expect(queue.flush(async () => false)).resolves.toBe(false)
    expect(queue.hasUnsaved()).toBe(true)
    await expect(queue.flush(async () => true)).resolves.toBe(true)
    expect(queue.hasUnsaved()).toBe(false)
  })

  it('single-flights concurrent flush callers and markSaved commits submission revision', async () => {
    const queue = new RevisionSaveQueue()
    queue.markDirty()
    const gate = deferred<boolean>()
    let saves = 0
    const save = () => {
      saves += 1
      return saves === 1 ? gate.promise : Promise.resolve(true)
    }
    const a = queue.flush(save)
    const b = queue.flush(save)
    await Promise.resolve()
    queue.markDirty()
    gate.resolve(true)
    const results = await Promise.all([a, b])
    expect(results.every(Boolean)).toBe(true)
    expect(saves).toBe(2)
    queue.markDirty()
    expect(queue.hasUnsaved()).toBe(true)
    queue.markSaved()
    expect(queue.hasUnsaved()).toBe(false)
  })
})
