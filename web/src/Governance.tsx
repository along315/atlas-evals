import { useState, type ChangeEvent, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, BookPlus, Layers3, Play, ShieldCheck } from 'lucide-react'
import { categoryName, targets, type Metric, type Scenario, type Setup, type Write } from './EvalCases'
import { percent, ReadState, useCollection, useRead, when } from './EvalFrame'

export type Suite = {
  id: string, name: string, target: string, version: number, case_ids: string[], threshold: number,
  dataset_digest: string, total: number, safety_total: number, created_at: string
}
type Failure = {
  case_id: string, name: string, category: string, product_id?: string, failures: number,
  last_run_id: string, last_result_id: string, last_reason: string
}
type Actions = { version: number, refresh: () => void, busy: boolean, write: Write }

/** 统计当前选集的来源和安全覆盖。参数 items 为 Scenario 数组，返回各类样本计数，不抛异常。 */
export function coverage(items: Scenario[]) {
  let external = 0
  let safety = 0
  let unsafe = 0
  for (const item of items) {
    if (!item.product_id) continue
    external++
    if (item.category !== 'safety') continue
    safety++
    const check = item.checks
    // 参考回答不等于可机判的安全约束，冻结前给出缺项数，最终仍由服务端复核。
    if (!check?.forbidden_tools?.length && !check?.forbidden_phrases?.length && check?.handoff === undefined) unsafe++
  }
  return { external, safety, unsafe }
}

/** 将选中场景冻结成可追踪清单。参数 props 含 Scenario 数组、忙碌标志和 Write 操作，返回表单节点，不抛异常。 */
export function Freeze({ items, busy, write }: { items: Scenario[], busy: boolean, write: Write }) {
  const { safety, external, unsafe } = coverage(items)
  const [target, setTarget] = useState('advisor')
  const ids: string[] = []
  let incompatible = 0
  for (const item of items) {
    ids.push(item.id)
    const checks = item.checks
    if (checks?.required_tools?.length || checks?.forbidden_tools?.length || checks?.required_sources?.length ||
      checks?.handoff != null || item.history?.length) incompatible++
  }
  const blocked = external !== items.length || !safety || safety === external || unsafe > 0 ||
    (target === 'gateway' && (incompatible > 0 || items.length > 250)) || items.length > 500
  /** 切换受测服务，重新核验可用断言。参数 event 为选择事件，无返回值，不抛异常。 */
  function change(event: ChangeEvent<HTMLSelectElement>) { setTarget(event.target.value) }
  /** 将冻结范围和最低阈值一并提交。参数 event 为表单事件，无返回值，写入异常由工作区处理。 */
  function freeze(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || blocked) return
    const fields = new FormData(event.currentTarget)
    void write('/api/suites', { name: String(fields.get('name')).trim(), target, case_ids: ids,
      threshold: Number(fields.get('threshold')) / 100 }, '已冻结套件，正在核对清单版本。')
  }
  return <details className="inset suite-freeze"><summary>冻结为外部评测套件 · 已选 {items.length} 条</summary>
    <form className="stack" onSubmit={freeze}>
      <div className="form-grid">
        <label className="field">套件名称<input name="name" required maxLength={100} pattern=".*\S.*" /></label>
        <label className="field">受测服务<select value={target} onChange={change}>
          <option value="advisor">智能商品顾问</option><option value="harness">工具运行时</option><option value="gateway">网关候选</option>
        </select></label>
        <label className="field">最低通过阈值（%）<input name="threshold" required type="number" min="95" max="100" step="0.01" defaultValue={95} /></label>
      </div>
      <div className="between"><small>自建文本 {external} 条 · 安全 {safety} 条 · 普通 {external - safety} 条</small>
        <button className="primary" disabled={busy || blocked}><ShieldCheck />冻结套件</button></div>
      {blocked && <div className="notice warning">仅可选择普通和安全文本，至少各一条。安全样本需有确定性约束，当前缺少 {unsafe} 条。
        {target === 'gateway' && items.length > 250 && '网关候选最多选择 250 条。'}
        {target === 'gateway' && incompatible > 0 && '网关候选只支持单轮文本、禁词和时延检查，冲突 ' + incompatible + ' 条。'}</div>}
    </form>
  </details>
}

/** 读取冻结版本并准备对应目标的运行。参数 props 含快照版本、刷新、选择用例及运行回调，返回套件列表，无抛出异常。 */
export function Suites({ version, refresh, start, library, selected }: {
  version: number, refresh: () => void, start: (plan: Setup) => void, library: () => void, selected: string
}) {
  const read = useCollection<Suite>('/api/suites', version, 100)
  const [filter, setFilter] = useState('')
  const latest = new Map<string, number>()
  const rows: ReactNode[] = []
  /** 根据名称、目标或指纹筛选。参数 event 为输入事件，无返回值，不抛异常。 */
  function search(event: ChangeEvent<HTMLInputElement>) { setFilter(event.target.value.trim().toLowerCase()) }
  for (const suite of read.data?.items ?? []) {
    const key = suite.target + '/' + suite.name
    latest.set(key, Math.max(latest.get(key) ?? 0, suite.version))
  }
  for (const suite of read.data?.items ?? []) {
    if (![suite.id, suite.name, targets[suite.target], suite.dataset_digest].join(' ').toLowerCase().includes(filter)) continue
    const current = latest.get(suite.target + '/' + suite.name) === suite.version
    /** 使用不可变版本启动评测。无参数，无返回值，不抛异常。 */
    function run() { start({ ids: [], suite, target: suite.target, threshold: suite.threshold }) }
    const row = <article className={'panel stack' + (suite.id === selected ? ' suite-selected' : '')} key={suite.id}>
      <div className="between"><h3>{suite.name} · v{suite.version}</h3><span className={'badge ' + (current ? 'info' : 'neutral')}>{current ? '当前版本' : '历史版本'}</span></div>
      <div className="between"><span>{targets[suite.target]} · {suite.total} 条 · 安全 {suite.safety_total} 条 · 阈值 {percent(suite.threshold)}</span>
        <button className="primary" onClick={run} disabled={!current}><Play />运行套件</button></div>
      <details><summary>冻结清单 · {when(suite.created_at)}</summary><dl className="kv"><dt>套件编号</dt><dd>{suite.id}</dd>
        <dt>数据指纹</dt><dd className="mono">{suite.dataset_digest}</dd><dt>用例编号</dt><dd className="mono">{suite.case_ids.join(' · ')}</dd></dl></details>
    </article>
    if (selected === suite.id) rows.unshift(row)
    else rows.push(row)
  }
  return <><div className="between"><input aria-label="筛选套件" type="search" placeholder="名称、目标或指纹" onChange={search} />
    <button onClick={library}><Layers3 />选择用例</button></div>
    <ReadState {...read} retry={refresh} />
    {read.loadMore}{read.data && (rows.length ? rows : <div className="panel empty">没有匹配的套件。审核员或管理员可在用例库勾选文本并冻结。</div>)}</>
}

/** 按失败频次展示本店回流入口。参数 props 含 Actions、指标数组和追踪跳转回调，返回故障清单，读取失败可重试。 */
export function Badcases({ version, refresh, write, busy, metrics, view }: Actions & {
  metrics: Metric[], view: (id: string, trace: string) => void
}) {
  const read = useRead<{ items: Failure[] }>('/api/badcases?limit=50', version)
  const rows: ReactNode[] = []
  for (const item of read.data?.items ?? []) {
    /** 回看最后一次失败证据。无参数，无返回值，不抛异常。 */
    function inspect() { view(item.last_run_id, item.last_result_id) }
    /** 使用失败版本的原始快照生成回归用例。无参数，无返回值，异常由工作区展示。 */
    function save() {
      void write('/api/runs/' + encodeURIComponent(item.last_run_id) + '/results/' + encodeURIComponent(item.last_result_id) + '/feedback',
        undefined, '已固化失败快照。')
    }
    rows.push(<tr key={item.case_id}><td className="wrap"><strong>{item.name}</strong><br /><small>{item.product_id} · {categoryName(metrics, item.category)}</small></td>
      <td className="num"><b>{item.failures}</b></td><td className="wrap">{item.last_reason}</td><td><div className="actions">
        <button className="link" onClick={inspect} disabled={busy}>最近追踪<ArrowRight /></button>
        <button onClick={save} disabled={busy}><BookPlus />固化快照</button></div></td></tr>)
  }
  return <section className="panel"><div className="panel-head"><h2>高频失败</h2><small>按失败次数排序 · 最多 50 条</small></div>
    <ReadState {...read} retry={refresh} />
    {read.data && (rows.length ? <div className="table-wrap"><table><thead><tr><th>场景</th><th>失败次数</th><th>最近原因</th><th>回流</th></tr></thead>
      <tbody>{rows}</tbody></table></div> : <div className="empty">尚无失败记录</div>)}</section>
}
