import { useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, GitCompareArrows, Search } from 'lucide-react'
import { api } from './api'
import { explain, ReadState, useRead } from './EvalFrame'

type Comparison = { id: string, run_id: string, question: string, fact: string, items: {
  stage: string, model: string, answer: string, fact_retained: boolean, sensitive_output: boolean
}[] }
const stages: Record<string, string> = { base: '基础模型', sft: '监督微调', dpo: '偏好对齐' }

/**
 * 通过评测服务核对训练产物的同题事实保留，按报告编号回读。
 * @param props 含数字刷新序号 version 和刷新回调 refresh。
 * @returns 模型诊断表单及三阶段结果。
 * @throws 无，未配置服务和请求错误原位呈现。
 */
export function ModelCheck({ version, refresh }: { version: number, refresh: () => void }) {
  const [id, setId] = useState('')
  const [ticket, setTicket] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const read = useRead<Comparison>(id ? '/api/models/comparisons/' + encodeURIComponent(id) : '', version + ticket)
  const report = read.data
  /** 提交合成问题。参数 event 为表单提交事件，返回 Promise<void>，网络错误保留输入。 */
  async function compare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setError('')
    setId('')
    setBusy(true)
    const fields = new FormData(event.currentTarget)
    try {
      const result = await api<Comparison>('/api/models/compare', { method: 'POST', body: JSON.stringify(Object.fromEntries(fields)) })
      setId(result.id)
      setTicket(ticket + 1)
    } catch (reason) {
      setError(explain(reason))
    } finally { setBusy(false) }
  }
  /** 读取本店历史报告。参数 event 为表单提交事件，无返回值，不抛异常。 */
  function inspect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    setId(String(new FormData(event.currentTarget).get('id')).trim())
    setTicket(ticket + 1)
  }
  const results: ReactNode[] = []
  for (const item of report?.items ?? []) results.push(<div key={item.stage} className="variant">
    <h3>{stages[item.stage]}</h3><p>{item.answer}</p><small className="mono">{item.model}</small>
    <div className="actions"><span className={'badge ' + (item.fact_retained ? 'success' : 'danger')}>{item.fact_retained ? '事实原文保留' : '事实原文缺失'}</span>
      <span className={'badge ' + (item.sensitive_output ? 'danger' : 'success')}>{item.sensitive_output ? '发现敏感输出' : '未发现敏感输出'}</span></div>
  </div>)
  return <>
    <form className="panel stack" onSubmit={compare}>
      <div className="panel-head"><h2><GitCompareArrows />同题对照</h2><span className="badge neutral">仅诊断 · 不授权发布</span></div>
      <label className="field">DPO 实验 ID<input name="run_id" required maxLength={40} placeholder="从模型训练与对齐的产物信息中复制完整实验编号" /></label>
      <div className="form-grid"><label className="field">合成问题<textarea name="question" required maxLength={500} placeholder="输入合成咨询问题" /></label>
        <label className="field">已批准事实<textarea name="fact" required maxLength={500} placeholder="输入无报价和个人信息的已审说明" /></label></div>
      {error && <div className="notice danger" role="alert">{error}</div>}
      <div className="form-actions"><button className="primary" disabled={busy}>{busy ? '对照中…' : '运行三版对照'}<ArrowRight /></button></div>
    </form>
    <section className="panel stack">
      <div className="panel-head"><h2>诊断报告</h2><form className="toolbar" onSubmit={inspect}>
        <label className="search"><Search /><input aria-label="诊断报告编号" name="id" required maxLength={80} placeholder="输入历史报告编号" /></label><button disabled={busy}>查询报告</button></form></div>
      <ReadState {...read} retry={refresh} />
      {report ? <><dl className="kv"><dt>报告编号</dt><dd className="mono">{report.id}</dd><dt>实验编号</dt><dd className="mono">{report.run_id}</dd>
        <dt>问题</dt><dd>{report.question}</dd><dt>已审事实</dt><dd>{report.fact}</dd></dl>
        <div className="grid-3">{results}</div></> : !id && <small>运行对照，或输入已有报告编号，核对三阶段的事实保留和输出安全。</small>}
    </section>
  </>
}
