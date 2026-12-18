/**
 * 修订版保存队列：只把最新修订落库视为“已保存”。
 * - 保存期间的新修改会继续排入下一轮，旧请求完成不能覆盖较新状态；
 * - 单飞执行，并发调用 flush 会等待当前保存后补齐最新修订；
 * - 失败保留未保存标记，重试从最新快照重新保存。
 */
export class RevisionSaveQueue {
  private revision = 0
  private saved = 0
  private inFlight: Promise<boolean> | null = null

  markDirty(): void {
    this.revision += 1
  }

  /** 外部提交成功已覆盖当前修订时调用。 */
  markSaved(): void {
    this.saved = this.revision
  }

  hasUnsaved(): boolean {
    return this.revision > this.saved
  }

  get pendingRevision(): number {
    return this.revision
  }

  get savedRevision(): number {
    return this.saved
  }

  async flush(save: () => Promise<boolean>): Promise<boolean> {
    if (this.inFlight) {
      const ok = await this.inFlight
      return ok && this.hasUnsaved() ? this.flush(save) : ok
    }
    const run = (async () => {
      while (this.hasUnsaved()) {
        const targetRevision = this.revision
        const ok = await save()
        if (!ok) return false
        this.saved = Math.max(this.saved, targetRevision)
      }
      return true
    })()
    let tracked: Promise<boolean>
    tracked = run.finally(() => {
      if (this.inFlight === tracked) this.inFlight = null
    })
    this.inFlight = tracked
    return tracked
  }
}
