export type Mode = 'react' | 'planning'
export type RunStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'interrupted' | 'limit_reached'
export interface ToolCall { id: string; tool_name: string; arguments: Record<string, unknown> }
export interface Message {
  id: string; type: 'user' | 'assistant' | 'tool'; run_id: string | null; created_at: string
  text?: string; tool_calls?: ToolCall[]; tool_call_id?: string; content?: string; is_error?: boolean
  step_id?: string | null; is_final?: boolean
}
export interface Step {
  id: string; title: string; instruction: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'skipped'; result: string | null
  kind?: 'work' | 'acceptance'; acceptance_ids?: string[]; evidence_ids?: string[]
}
export interface Plan { version: number; summary: string; steps: Step[] }
export interface RunEvent { seq: number; type: string; data: Record<string, unknown>; created_at: string }
export interface Verification {
  status: 'passed' | 'failed' | 'unverified'; reason: string; evidence_ids: string[]
  method: 'execution' | 'review' | 'none'
  checks?: AcceptanceResult[]
}
export interface AcceptanceResult {
  criterion_id: string; status: 'passed' | 'failed' | 'unverified'; reason: string; evidence_ids: string[]
}
export interface Evidence {
  tool_call_id: string; step_id?: string | null; run_id: string
  status: 'passed' | 'failed' | 'unverified'; reason: string
  check_id?: string | null; checks?: AcceptanceResult[]; artifacts: Record<string, string>
}
export const verificationLabels = { passed: '验收通过', failed: '验收未通过', unverified: '未验证' }
export interface Run {
  id: string; session_id: string; mode: Mode; status: RunStatus; model_calls: number
  plans: Plan[]; events: RunEvent[]; error: string | null; created_at: string; replans: number
  finished_at?: string | null
  phase?: 'executing' | 'finalizing'
  stop_reason?: 'timeout' | 'call_budget' | 'repeated_failure' | 'planner_timeout' | null
  output_artifacts?: Record<string, string>
  verification?: Verification
  evidence?: Evidence[]
  acceptance_criteria?: { id: string; description: string }[]
  capabilities?: Record<string, unknown>
  task?: { kind: string; deliverable: string; code_only: boolean } | null
}
export interface SessionSummary {
  id: string; title: string; created_at: string; updated_at: string; active_run_id?: string | null
}
export interface Session extends SessionSummary { messages: Message[]; runs: Run[] }
export interface Health {
  api_key_configured: boolean; bash_available: boolean; assistant_model: string
  assistant_effort: string; reviewer_model: string; workspace: string
  planner_request_timeout_seconds?: number
  bash_command_max_chars?: number
  planner_model?: string; planner_effort?: string
  planner_max_tokens?: number; planner_max_tokens_limit?: number
  storage_warnings: string[]; test_environment?: boolean
}
export const isActive = (run: Run) => run.status === 'queued' || run.status === 'running'
export const statusLabels: Record<RunStatus, string> = {
  queued: '等待执行', running: '正在执行', completed: '执行已结束', partial: '部分完成', failed: '执行失败',
  cancelled: '已取消', interrupted: '已中断', limit_reached: '达到执行限额',
}
