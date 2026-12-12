import { createContext, useContext, useEffect, useState } from 'react'

export interface ActiveTask { summary: string; startedAt: number }
export type ActiveTasks = Record<string, ActiveTask>

export const ProcessingContext = createContext<{
  activeTasks: ActiveTasks
  startTask: (ticketId: string, summary: string) => void
  finishTask: (ticketId: string) => void
}>({ activeTasks: {}, startTask: () => undefined, finishTask: () => undefined })

export const useProcessing = () => useContext(ProcessingContext)

export function TaskStatus({ task, className = '' }: { task: ActiveTask; className?: string }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 100)
    return () => window.clearInterval(timer)
  }, [])
  return <span role="status" className={`inline-flex min-w-0 items-center gap-2 text-[12px] ${className}`}>
    <span className="min-w-0 truncate">{task.summary}</span>
    <span className="shrink-0 font-mono tabular-nums">· {Math.max(0, (now - task.startedAt) / 1000).toFixed(1)}s</span>
  </span>
}

export function ProcessingBar() {
  const { activeTasks } = useProcessing()
  const tasks = Object.entries(activeTasks)
  if (!tasks.length) return null
  return <div className="relative shrink-0 border-b border-line bg-panel px-5 py-2 text-dim">
    <div className="flex flex-wrap gap-x-6 gap-y-1">
      {tasks.map(([id, task]) => <TaskStatus key={id} task={task} />)}
    </div>
    <div aria-hidden="true" className="processing-line absolute right-0 bottom-0 left-0 h-px" />
  </div>
}
