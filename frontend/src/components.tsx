import { Check, ChevronDown, Circle, CircleAlert, Clock3, LoaderCircle, Terminal, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useEffect, useState } from 'react'
import type { Message, Run, ToolCall } from './types'
import { isActive, statusLabels, verificationLabels } from './types'

export function Markdown({ text }: { text: string }) {
  return <div className="markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown></div>
}

export function ToolCard({ call, result, run }: { call: ToolCall; result?: Message; run?: Run }) {
  const review = run?.events.find(event => event.type === 'tool_review' && event.data.tool_call_id === call.id)
  const started = run?.events.some(event => event.type === 'tool_started' && event.data.tool_call_id === call.id)
  const denied = review?.data.should_allow === false
  const pending = !result && run && isActive(run)
  const label = denied ? '审核拒绝' : result ? (result.is_error ? '执行异常' : '执行完成')
    : pending ? (started ? '执行中' : '等待审核') : '已结束'
  let output = result?.content ?? ''
  try {
    const parsed = JSON.parse(output)
    output = [parsed.stdout, parsed.stderr, parsed.error,
      parsed.timed_out ? '命令执行超时。' : '',
      parsed.truncated ? '输出已截断。' : '',
      parsed.log_paths ? `完整日志：${Object.values(parsed.log_paths).join('；')}` : '',
      parsed.check_result ? `核验：${parsed.check_result.reason}` : '',
      parsed.exit_code !== undefined ? `退出码：${parsed.exit_code ?? '未执行'}` : '',
    ].filter(Boolean).join('\n') || JSON.stringify(parsed, null, 2)
  } catch { /* Tool results may be plain text. */ }
  return <details className={`tool-card ${result?.is_error || denied ? 'tool-error' : ''}`}>
    <summary><Terminal size={15} /><span>{call.tool_name}</span>
      <span className="tool-label">{pending && <LoaderCircle size={12} className="spin" />}{label}</span>
      <ChevronDown size={14} className="chevron" /></summary>
    <div className="tool-body">
      <div className="micro-label">命令</div><pre>{String(call.arguments.command ?? JSON.stringify(call.arguments, null, 2))}</pre>
      {review && <div className={`review-note ${denied ? 'danger' : ''}`}>
        {denied ? '未获准执行' : '审核通过'}{typeof review.data.reason === 'string' && ` · ${review.data.reason}`}
      </div>}
      {output && <><div className="micro-label">结果</div><pre>{output}</pre></>}
    </div>
  </details>
}

export function ExecutionPanel({ run, onClose }: { run?: Run; onClose: () => void }) {
  const [clock, setClock] = useState(Date.now)
  useEffect(() => {
    if (!run || !isActive(run)) return
    setClock(Date.now())
    const timer = window.setInterval(() => setClock(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [run?.id, run?.status])
  const end = run?.finished_at ? Date.parse(run.finished_at) : clock
  const elapsed = run ? Math.max(0, Math.floor((end - Date.parse(run.created_at)) / 1000)) : 0
  const phaseLabel = run?.phase === 'finalizing' && isActive(run) ? '正在收尾' : run ? statusLabels[run.status] : ''
  const stopLabels = { timeout: '达到执行时限', call_budget: '保留调用用于收尾', repeated_failure: '重复失败或未取得进展', planner_timeout: '重新规划请求超时' }
  const plan = run?.plans.at(-1)
  const completed = plan?.steps.filter(step => step.status === 'completed').length ?? 0
  const progress = plan?.steps.length ? completed / plan.steps.length * 100 : 0
  const events = run?.events.filter(event => ['tool_review', 'tool_started', 'tool_result', 'run_finalizing', 'run_finished', 'output_rejected', 'check_blocked', 'planner_timeout'].includes(event.type)) ?? []
  return <>
    <div className="panel-heading"><span>执行详情</span><button className="icon-button mobile-only" onClick={onClose} aria-label="关闭执行详情"><X size={18} /></button><span className="micro-label desktop-only">LIVE TRACE</span></div>
    {run ? <div className="execution-content">
      <div className="run-overview"><span className={`state-dot ${isActive(run) ? 'pulsing' : ''}`} /><span>{phaseLabel}</span><span className="mode-tag">{run.mode === 'react' ? 'ReAct' : 'Planning'}</span></div>
      <div className="usage-line"><span>已用时间</span><strong>{Math.floor(elapsed / 60)} 分 {elapsed % 60} 秒</strong></div>
      {run.stop_reason && <p className="muted small">{stopLabels[run.stop_reason]}</p>}
      <div className="usage-line"><span>模型调用</span><strong>{run.model_calls}</strong></div>
      <section className="plan-section" aria-label="任务验收">
        <div className="section-caption"><span>任务验收</span><strong>{verificationLabels[run.verification?.status ?? 'unverified']}</strong></div>
        <p className="plan-summary">{run.verification?.reason ?? '此历史运行没有验收记录。'}</p>
        {run.verification?.method === 'review' && <p className="muted small">基于内容检查，未进行程序执行验证。</p>}
        {!!run.verification?.checks?.length && <ul className="acceptance-checks">
          {run.verification.checks.map(check => <li key={check.criterion_id} data-status={check.status}>
            <strong>{check.criterion_id} · {verificationLabels[check.status]}</strong>
            <p>{run.acceptance_criteria?.find(item => item.id === check.criterion_id)?.description}</p>
            <p className="muted small">{check.reason}</p>
            {!!check.evidence_ids.length && <details><summary>证据来源与版本</summary>
              {check.evidence_ids.map(id => {
                const evidence = run.evidence?.find(item => item.tool_call_id === id)
                const source = run.plans.flatMap(item => item.steps).find(step => step.id === evidence?.step_id)
                return <div className="receipt-detail" key={id}><code>{id}</code>
                  <p className="muted small">{source ? `来源步骤：${source.title}` : '来源：本次运行'}；复用时核对源码版本及文件哈希。</p>
                  {Object.entries(evidence?.artifacts ?? {}).map(([name, hash]) => <p key={name}><code>{name}</code><br /><code className="artifact-hash">{hash}</code></p>)}
                </div>
              })}
            </details>}
          </li>)}
        </ul>}
        {!!run.verification?.evidence_ids.length && <details><summary>查看验证凭据</summary>
          {run.verification.evidence_ids.map(id => <p key={id}><code>{id}</code></p>)}
        </details>}
      </section>
      {!!Object.keys(run.output_artifacts ?? {}).length && <section className="plan-section">
        <div className="section-caption"><span>已登记文件</span></div>
        {Object.entries(run.output_artifacts ?? {}).map(([name, hash]) => <details className="artifact-detail" key={name}><summary><code>{name}</code></summary><p className="muted small">SHA256</p><code className="artifact-hash">{hash}</code></details>)}
        <p className="muted small">文件登记与任务验收分别显示。</p>
      </section>}
      {run.mode === 'planning' && <section className="plan-section">
        <div className="section-caption"><span>任务计划</span>{plan && <span>v{plan.version} · {completed}/{plan.steps.length}</span>}</div>
        {plan ? <>
          <p className="plan-summary">{plan.summary}</p>
          <div className="plan-progress"><span style={{ width: `${progress}%` }} /></div>
          <ol className="steps">{plan.steps.map((step, index) => <li key={step.id} className={`step step-${step.status}`}>
            <div className="step-marker">{step.status === 'completed' ? <Check size={13} /> : step.status === 'running'
              ? <LoaderCircle size={13} className="spin" /> : step.status === 'failed' ? <X size={13} /> : index + 1}</div>
            <details open={step.status === 'running' || step.status === 'failed'}><summary>{step.title}</summary><p>{step.instruction}</p>{step.result && <p className="step-result">{step.result}</p>}</details>
          </li>)}</ol>
          {run.plans.length > 1 && <details className="plan-history"><summary>查看之前的计划（{run.plans.length - 1}）</summary>{run.plans.slice(0, -1).map(previous => <div key={previous.version}><strong>v{previous.version} · {previous.summary}</strong>{previous.steps.map(step => <p key={step.id}>{step.title} · {step.status === 'completed' ? '已完成' : step.status === 'failed' ? '失败' : '已调整'}</p>)}</div>)}</details>}
        </> : <div className="planning-placeholder">{isActive(run) ? <><LoaderCircle size={16} className="spin" />正在制定计划…</> : '本次运行未生成计划。'}</div>}
      </section>}
      {run.error && <div className="run-error"><CircleAlert size={16} /><span>{run.error}</span></div>}
      <section className="activity-section"><div className="section-caption"><span>运行记录</span><Clock3 size={13} /></div>
        {events.length ? <div className="activity-list">{events.slice(-30).map(event => {
          const label = event.type === 'tool_review' ? (event.data.should_allow ? '工具审核通过' : '工具审核拒绝')
            : event.type === 'tool_started' ? '开始执行工具' : event.type === 'tool_result' ? '已收到工具结果'
            : event.type === 'run_finalizing' ? '正在收尾' : event.type === 'output_rejected' ? '响应已纠偏'
            : event.type === 'check_blocked' ? '检查已停止自动重试' : event.type === 'planner_timeout' ? '规划超时，转入直接执行' : '本次运行结束'
          return <div className="activity-item" key={event.seq}><Circle size={7} /><span>{label}</span><time>{new Date(event.created_at).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' })}</time></div>
        })}</div> : <p className="muted small">执行记录将在这里实时更新。</p>}
      </section>
    </div> : <div className="empty-trace"><div className="trace-diagram"><span /><span /><span /></div><h3>每一步，都有迹可循</h3><p>发送任务后，在这里查看<br />计划进度、工具审核和执行结果。</p><div className="trace-example"><Circle size={9} /> 理解目标 <span>→</span> 执行任务 <span>→</span> 返回结果</div></div>}
    <div className="panel-footer"><span className="state-dot" />本地工作区 · 工具调用经独立审核</div>
  </>
}
