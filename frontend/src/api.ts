import type { Run, RunEvent, Session } from './types'

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  } catch {
    throw new Error('无法连接本地服务，请确认后端正在运行。')
  }
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    throw new Error(typeof data?.detail === 'string' ? data.detail : `请求失败（${response.status}），请检查输入或服务状态。`)
  }
  return data as T
}

export function applyEvent(session: Session, runId: string, event: RunEvent): Session {
  const old = session.runs.find(run => run.id === runId)
  if (!old || old.events.some(item => item.seq === event.seq)) return session
  const run: Run = { ...old, events: [...old.events, event] }
  let messages = session.messages
  const data = event.data
  if (event.type === 'message' || event.type === 'tool_result') {
    const message = data.message as Session['messages'][number]
    if (!messages.some(item => item.id === message.id)) messages = [...messages, message]
  } else if (event.type === 'run_started') run.status = 'running'
  else if (event.type === 'model_started') run.model_calls = Number(data.model_calls)
  else if (event.type === 'task_updated') {
    run.task = data.task as Run['task']
    run.acceptance_criteria = data.acceptance_criteria as Run['acceptance_criteria']
  }
  else if (event.type === 'capabilities_updated') run.capabilities = data.capabilities as Run['capabilities']
  else if (event.type === 'evidence_updated') {
    const evidence = data.evidence as NonNullable<Run['evidence']>[number]
    run.evidence = [...(run.evidence ?? []).filter(item => item.tool_call_id !== evidence.tool_call_id), evidence]
  }
  else if (event.type === 'verification_updated') run.verification = data.verification as Run['verification']
  else if (event.type === 'artifacts_updated') run.output_artifacts = data.output_artifacts as Run['output_artifacts']
  else if (event.type === 'run_finalizing') {
    run.phase = 'finalizing'
    run.stop_reason = data.stop_reason as Run['stop_reason']
  }
  else if (event.type === 'plan_updated') run.plans = [...run.plans, data.plan as Run['plans'][number]]
  else if (event.type === 'step_updated') {
    const step = data.step as Run['plans'][number]['steps'][number]
    run.plans = run.plans.map(plan => plan.version === data.version
      ? { ...plan, steps: plan.steps.map(item => item.id === step.id ? step : item) } : plan)
  } else if (event.type === 'run_finished') {
    run.status = data.status as Run['status']
    run.error = data.error as string | null
    if (data.finished_at) run.finished_at = String(data.finished_at)
    if (data.phase) run.phase = data.phase as Run['phase']
    if (data.stop_reason) run.stop_reason = data.stop_reason as Run['stop_reason']
    if (data.output_artifacts) run.output_artifacts = data.output_artifacts as Run['output_artifacts']
    if (data.verification) run.verification = data.verification as Run['verification']
  }
  return { ...session, messages, runs: session.runs.map(item => item.id === run.id ? run : item) }
}
