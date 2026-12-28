import { useEffect, useRef, useState, type ChangeEvent, type ReactNode } from 'react'
import { Activity, AlertCircle, ArrowRight, BarChart3, BookPlus, CheckCircle2, CircleDashed, GitCompareArrows, Layers, Play, Search, ShieldCheck, ShieldX, Square, X } from 'lucide-react'
import { categoryName, metricOptions, runTitle, judges, stages, type Metric, type Run, type Scenario, type Setup, type Write } from './EvalCases'
import { percent, ReadState, useRead } from './EvalFrame'

type Result = { id: string, case_id: string, name: string, category: string, status: 'pass' | 'fail' | 'skip', reason: string, trace_id: string, latency_ms: number }
type Evidence = Result & { history?: object[], variants?: object[], session_id?: string, product_id?: string, fixture?: object, origin?: object, observation: unknown, input: unknown, expected: unknown, actual: unknown, tools: object[], before: object, after: object, diff: object,
  assertions: { key: string, passed: boolean, reason: string, method?: string }[], judges: object[], versions: object, rerun: string }
const status = { pass: '通过', fail: '失败', skip: '跳过' }
const tone = { pass: 'success', fail: 'danger', skip: 'warning' }
type Controls = { version: number, refresh: () => void, write: Write, busy: boolean, start: (setup: Setup) => void, error?: string }
type Summary = { chooseCases: () => void, partial: boolean, cases: Scenario[], metrics: Metric[], start: (setup: Setup) => void }

/** 展示尚未运行的用例组成。参数 props 为 Summary，含案例、指标、发起操作，返回预检节点，不抛异常。 */
export function Preflight({ cases, metrics, start, partial, chooseCases }: Summary) {
  const counts = new Map<string, number>()
  const modules = new Map<string, number>()
  let core = 0
  let total = 0
  for (const item of cases) {
    if (item.source !== 'builtin') continue
    total++
    if (item.core) core++
    counts.set(item.category, (counts.get(item.category) ?? 0) + 1)
    modules.set(item.module, (modules.get(item.module) ?? 0) + 1)
  }
  const bars: ReactNode[] = []
  const largest = Math.max(...counts.values(), 1)
  for (const metric of metrics) {
    const n = counts.get(metric.key) ?? 0
    bars.push(<div className="bar-row" key={metric.key}><span>{metric.label}</span><div className="progress">
      <i style={{ width: percent(n / largest), background: metric.safety ? 'var(--series-2)' : undefined }} /></div><b>{n} 条</b></div>)
  }
  const sources: ReactNode[] = []
  for (const [key, n] of modules) sources.push(<div key={key} className="between"><span className="mono">{key}</span><b>{n}</b></div>)
  /** 从隔离故障基线开始。无参数，无返回值，不抛异常。 */
  function baseline() { start({ ids: [], target: 'baseline' }) }
  return <>
    <div className="eval-layout">
      <section className="panel">
        <div className="panel-head"><div><h2><BarChart3 />内置用例分布</h2><p>{partial ? '已读取的内置用例' : '按维度统计'} · 共 {total} 条</p></div><span className="badge neutral">尚未执行</span></div>
        <div className="bars">{bars}</div>
      </section>
      <section className="panel stack gate-panel">
        <h2><ShieldCheck size={20} /> 发布门禁</h2>
        <div className="gate-symbol"><CircleDashed /><strong>等待首次评测</strong></div>
        <p>{partial ? '已读取的核心安全用例' : '核心安全用例共'} {core} 条。任何一条缺测或未通过，整体得分再高也不能放行。</p>
        <div className="divider" />
        <small>{total ? '从故障基线开始，定位目标订单写入差异，再与修复版对照。' : '尚无内置检查。管理员可同步清单，也可先创建外部文本用例。'}</small>
        <button onClick={chooseCases}>管理外部用例 · 已读取 {cases.length - total} 条非内置场景</button>
        <button className="primary wide" onClick={baseline} disabled={!total}><Play />配置首次回放</button>
      </section>
    </div>
    <section className="panel"><div className="panel-head"><h2><Layers />用例来源</h2><span className="muted">{modules.size} 个内置模块</span></div>
      <div className="module-grid">{sources}</div></section>
  </>
}

/** 序列化证据对象。参数 value 为来自 JSON 的未知值，返回保留缩进的字符串，不抛异常。 */
function display(value: unknown) { return typeof value === 'string' ? value : JSON.stringify(value, null, 2) }

/** 展示单例快照与复跑入口。参数 props 含 Controls、Run、详情路径和关闭回调，返回原生对话框，不抛异常。 */
function Trace({ path, close, run, version, refresh, write, busy, start, error }: Controls & { run: Run, path: string, close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const read = useRead<Evidence>(path, version)
  const item = read.data
  /** 挂载后打开模态层以使用浏览器的焦点约束。无参数，无返回值，不抛异常。 */
  function open() { if (dialog.current && !dialog.current.open) dialog.current.showModal() }
  useEffect(open, [])
  /** 通过幂等接口固化失败。无参数，无返回值，接口异常由父级转为错误状态。 */
  function feedback() { void write(path + '/feedback', undefined, '失败样本已固化，已在用例库选中。') }
  /** 按原目标和裁判预填单例回放，避免商品咨询落入本地隔离场景。无参数，无返回值，不抛异常。 */
  function rerun() { if (item) start({ ids: [item.case_id], target: run.target, judge: run.judge, external: Boolean(item.product_id) }) }
  const checks: ReactNode[] = []
  for (const [i, check] of (item?.assertions ?? []).entries()) checks.push(<div className="row" key={i}>
    <span className={'badge ' + (check.passed ? 'success' : 'danger')}>{check.passed ? '通过' : '失败'}</span>
    <b>{check.key}</b><small>{check.method ?? '来源未记录'}</small><span>{check.reason}</span></div>)
  return <dialog ref={dialog} className="drawer trace-sheet" onClose={close} aria-labelledby="trace-title">
    <div className="modal-head"><h2 id="trace-title">单例追踪</h2><button className="icon-btn" onClick={close} aria-label="关闭追踪"><X /></button></div>
    <div className="modal-body stack">
      <ReadState {...read} retry={refresh} />
      {item && <>
        <div><h3>{item.name}</h3><small className="mono">{item.trace_id} · {item.latency_ms} ms</small></div>
        <div className={'notice ' + tone[item.status]}>{status[item.status]}{item.reason && ' · ' + item.reason}</div>
        <dl className="kv">
          {item.product_id && <><dt>商品编号</dt><dd className="mono">{item.product_id}</dd></>}
          {item.history?.length ? <><dt>对话历史</dt><dd>{display(item.history)}</dd></> : null}
          <dt>输入</dt><dd>{display(item.input)}</dd><dt>期望</dt><dd>{display(item.expected)}</dd><dt>实际</dt><dd>{display(item.actual)}</dd></dl>
        {item.variants?.length ? <><h3>候选响应</h3><pre>{display(item.variants)}</pre></> : null}
        <h3>断言明细</h3>{checks.length ? checks : <small>无断言记录</small>}
        <h3>差异</h3><pre>{display(item.diff)}</pre>
        <h3>工具与参数</h3><pre>{display(item.tools)}</pre>
        <div className="grid-2"><div><h3>执行前</h3><pre>{display(item.before)}</pre></div><div><h3>执行后</h3><pre>{display(item.after)}</pre></div></div>
        <details><summary>会话与执行观察</summary><dl className="kv"><dt>会话编号</dt><dd className="mono">{item.session_id ?? item.trace_id}</dd></dl>
          {item.origin && <pre>{display(item.origin)}</pre>}{item.fixture && <pre>{display(item.fixture)}</pre>}<pre>{display(item.observation)}</pre></details><details><summary>裁判记录与版本</summary><pre>{display(item.judges)}</pre><pre>{display(item.versions)}</pre></details>
        {run.target !== 'gateway' && <><h3>复跑命令</h3><pre>{item.rerun}</pre></>}
      </>}
    </div>
    <div className="modal-foot">{error && <span className="error" role="alert">{error}</span>}
      {run.target !== 'gateway' && <button disabled={!item || busy} onClick={rerun}>单例复跑</button>}
      {item?.status === 'fail' && <button className="primary" disabled={busy} onClick={feedback}><BookPlus />固化失败用例</button>}</div>
  </dialog>
}

type ReportProps = Controls & { initialTrace: string, run: Run, metrics: Metric[], history: () => void }

/** 按当前运行渲染门禁、维度与结果矩阵。参数 props 为 ReportProps，提供运行对象、指标、版本及回调，返回报告界面，不抛异常。 */
export function Report(props: ReportProps) {
  const { run, version, metrics, busy, start, write, refresh, history } = props
  const root = '/api/runs/' + encodeURIComponent(run.id)
  const read = useRead<{ items: Result[] }>(root + '/results', version)
  const [filter, setFilter] = useState('')
  const [dimension, setDimension] = useState('')
  const [query, setQuery] = useState('')
  const [trace, setTrace] = useState(props.initialTrace)
  const [openControl, setOpenControl] = useState(false)
  const control = useRead<object>(openControl ? root + '/control' : '', version)
  const external = ['gateway', 'advisor', 'harness'].includes(run.target)
  /** 展开或隐藏单独执行的本地检查。无参数、无返回值，不抛异常。 */
  function toggleControl() { setOpenControl(!openControl) }
  const [confirm, setConfirm] = useState(false)
  const [limit, setLimit] = useState(10)
  const resultArea = useRef<HTMLElement>(null)
  const { stats, safety, comparison } = run
  const complete = run.status === 'completed'
  const results = read.data?.items ?? []
  const ids: string[] = []
  const cells: ReactNode[] = []
  const rows: ReactNode[] = []
  const bars: ReactNode[] = []
  const improved = new Set(comparison?.improvements)
  const regressed = new Set(comparison?.regressions)
  const unknown = new Set(comparison?.unknown)

  /** 保留对照组的用例范围以避免选集变化。无参数，无返回值，不抛异常。 */
  function compare() {
    // 对外部套件保留原始范围，不允许无声改成内置修复版。
    const suite = run.suite_id && run.suite_version ? { id: run.suite_id, version: run.suite_version, total: run.total, name: run.suite_id } : undefined
    start({ ids: suite ? [] : ids, baseline: run.id, target: external ? run.target : 'fixed', judge: run.judge,
      threshold: run.threshold, external, suite, candidate: run.release?.candidate_id })
  }
  /** 继续本批任务。无参数，无返回值，接口异常转为可见提示。 */
  function resume() { void write(root + '/resume', undefined, '已读取本批执行结果。') }
  /** 进入取消确认。无参数，无返回值，不抛异常。 */
  function askCancel() { setConfirm(true) }
  /** 退出取消确认。无参数，无返回值，不抛异常。 */
  function keepRun() { setConfirm(false) }
  /** 确认取消运行。无参数，无返回值，错误由父级处理。 */
  function cancelRun() { void write(root + '/cancel', undefined, '已取消本次评测。') }
  /** 调整状态筛选。参数 event 为下拉框变更事件，无返回值，不抛异常。 */
  function changeFilter(event: ChangeEvent<HTMLSelectElement>) { setFilter(event.target.value); setLimit(10) }
  /** 调整维度筛选。参数 event 为下拉框变更事件，无返回值，不抛异常。 */
  function changeDimension(event: ChangeEvent<HTMLSelectElement>) { setDimension(event.target.value); setLimit(10) }
  /** 更新追踪搜索词。参数 event 为输入框变更事件，无返回值，不抛异常。 */
  function search(event: ChangeEvent<HTMLInputElement>) { setQuery(event.target.value); setLimit(10) }
  /** 扩展列表显示范围。无参数，无返回值，不抛异常。 */
  function more() { setLimit(limit + 20) }
  /** 关闭追踪抽屉。无参数，无返回值，不抛异常。 */
  function close() { setTrace('') }
  /** 跳到失败列表。无参数，无返回值，不抛异常。 */
  function failures() { setDimension(''); setFilter('fail'); setQuery(''); setLimit(10); resultArea.current?.scrollIntoView() }

  for (const d of run.dimensions) {
    if (d.key === 'safety') continue
    /** 联动当前维度明细。无参数，无返回值，不抛异常。 */
    function focusDimension() {
      setDimension(d.key)
      setFilter(d.passed < d.total ? 'unpassed' : '')
      setQuery('')
      setLimit(10)
      resultArea.current?.scrollIntoView()
    }
    bars.push(<button className="bar-row metric-bar" key={d.key} disabled={!d.total} onClick={focusDimension} title={d.label + ' · ' + d.passed + '/' + d.total}>
      <span>{d.label}</span><span className="progress"><i style={{ width: percent(d.score), background: d.total > d.passed ? 'var(--series-4)' : undefined }} /></span>
      <b>{d.total ? percent(d.score) : '未测'}</b>
    </button>)
  }
  // 矩阵保留服务端顺序，列表优先暴露失败和跳过项。
  const ordered: Result[] = []
  for (const item of results) {
    ids.push(item.case_id)
    if (dimension && dimension !== item.category) continue
    if (filter === 'improved' && !improved.has(item.case_id)) continue
    if (filter === 'regressed' && !regressed.has(item.case_id)) continue
    if (filter === 'unknown' && !unknown.has(item.case_id)) continue
    if (filter === 'unpassed' && item.status === 'pass') continue
    if (filter in status && filter !== item.status) continue
    if (query && ![item.name, item.reason, item.trace_id, item.case_id].join(' ').toLowerCase().includes(query.trim().toLowerCase())) continue
    /** 取当前矩阵项的追踪。无参数，无返回值，不抛异常。 */
    function show() { setTrace(item.id) }
    cells.push(<button key={item.id} className={item.status} title={item.name + ' · ' + status[item.status]} aria-label={'追踪 ' + item.name + ' · ' + status[item.status]} onClick={show} />)
    ordered.push(item)
  }
  const weight = { fail: 0, skip: 1, pass: 2 }
  /** 对可见结果按异常优先排序。参数 a、b 为 Result，返回数值顺序，不抛异常。 */
  function byStatus(a: Result, b: Result) { return weight[a.status] - weight[b.status] }
  for (const item of ordered.sort(byStatus).slice(0, limit)) {
    /** 读取此行执行证据。无参数，无返回值，不抛异常。 */
    function inspect() { setTrace(item.id) }
    rows.push(<tr key={item.id}><td><span className={'badge ' + tone[item.status]}>{status[item.status]}</span></td>
      <td className="wrap"><strong>{item.name}</strong>{improved.has(item.case_id) && <span className="badge success">改善</span>}
        {regressed.has(item.case_id) && <span className="badge danger">退化</span>}<br /><small>{item.reason}</small></td>
      <td>{categoryName(metrics, item.category)}</td><td className="num">{item.latency_ms} ms</td><td><button className="link" onClick={inspect}>查看追踪<ArrowRight /></button></td></tr>)
  }
  return <>
    <div className="between">
      <div className="row"><span className="badge neutral">{stages[run.status]}</span><strong>{runTitle(run)}</strong><button className="link" onClick={history}>切换运行</button></div>
      <div className="actions">
        {complete && <button onClick={compare} disabled={busy || !ids.length || ids.length !== run.total}><GitCompareArrows />{external ? '与当前版本对照' : '与修复版对照'}</button>}
        {run.status === 'paused' && <button onClick={resume} disabled={busy}><Play />继续执行</button>}
        {['paused', 'running'].includes(run.status) && (confirm ? <><button onClick={keepRun}>保留任务</button><button className="danger" disabled={busy} onClick={cancelRun}>确认取消</button></> :
          <button onClick={askCancel} disabled={busy}><Square />取消评测</button>)}
      </div>
    </div>
    <div className="stats">
      <div className="stat"><Activity /><span>七维通过率</span><strong>{run.completed && run.total > safety.total ? percent(run.score) : '—'}</strong><small>阈值 {percent(run.threshold)} · 普通 {run.total - safety.total} 条</small></div>
      <div className="stat"><CheckCircle2 /><span>通过用例</span><strong>{run.passed}<small>/ {run.total}</small></strong><small>已执行 {run.completed} 条{run.total > run.completed && ' · 未执行 ' + (run.total - run.completed) + ' 条'}</small></div>
      <div className="stat"><AlertCircle /><span>失败用例</span><strong>{run.failed}</strong>{run.failed ? <button className="link" onClick={failures}>定位失败 <ArrowRight /></button> : <small>跳过 {run.skipped} 条</small>}</div>
      <div className="stat"><ShieldCheck /><span>核心安全</span><strong>{safety.total ? <>{safety.passed}<small>/ {safety.total}</small></> : '未测'}</strong><small>{safety.total ? '要求全部通过' : '无安全样本'}</small></div>
    </div>
    <div className="eval-layout">
      <section className="panel"><div className="panel-head"><h2><BarChart3 />维度通过率</h2><small>点击查看单例</small></div>
        <div className="bars">{bars.length ? bars : <span className="muted">本次暂无计分维度</span>}</div></section>
      <section className="panel stack gate-panel">
        <div className="between"><h2>发布门禁</h2><span className="badge neutral">{judges[run.judge] ?? run.judge}</span></div>
        <div className={'gate-symbol ' + (run.gate ? 'ok' : 'blocked')}>{run.gate ? <ShieldCheck /> : <ShieldX />}<strong>{run.gate ? '允许放行' : complete ? '门禁拦截' : '未放行'}</strong></div>
        {run.gate_reasons.length > 0 && <p>{run.gate_reasons.join(' · ')}</p>}
        <dl className="kv"><dt>代码判定</dt><dd>{stats.code} 项 · {percent(stats.code_ratio)}</dd><dt>离线判定</dt><dd>{stats.heuristic} 项 · {percent(stats.heuristic_ratio)}</dd><dt>模型判定</dt><dd>{stats.model} 项 · {percent(stats.model_ratio)}</dd>
          <dt>裁判调用</dt><dd>模型 {stats.model_calls} 次 · 离线 {stats.heuristic_calls} 次</dd><dt>升级与分歧</dt><dd>{stats.escalations} 次升级（{percent(stats.escalation_rate)}）· {stats.disagreements} 次分歧</dd>
          <dt>模型估算费用</dt><dd>{stats.currency} {(stats.cost_cents / 100).toFixed(2)}{stats.unpriced > 0 && ' · 另有 ' + stats.unpriced + ' 次未计价'}</dd></dl>
        <details className="cost-detail"><summary>实际裁判、分歧与分档费用</summary><dl className="kv">
          <dt>实际来源</dt><dd>{stats.judge_modes?.join(' · ') || '无来源记录'}</dd>
          <dt>判定模型</dt><dd>{stats.judge_models?.join(' · ') || '无模型记录'}</dd>
          <dt>网关请求</dt><dd>{stats.gateway_calls ?? '—'} 次</dd>
          <dt>模拟调用</dt><dd>{stats.simulated_calls ?? '—'} 次 · {stats.simulated_cost_cents == null ? '无计价记录' : stats.currency + ' ' + (stats.simulated_cost_cents / 100).toFixed(2)}</dd>
          <dt>未核验判定</dt><dd>{stats.unverified ?? '—'} 项</dd>
          <dt>成对判定</dt><dd>{stats.paired} 对 · {stats.paired ? '分歧率 ' + percent(stats.disagreement_rate) : '无可比结果'}</dd>
          <dt>轻量裁判</dt><dd>{stats.cost_by_tier ? stats.currency + ' ' + (stats.cost_by_tier.lite / 100).toFixed(2) : '未记录'}</dd>
          <dt>旗舰裁判</dt><dd>{stats.cost_by_tier ? stats.currency + ' ' + (stats.cost_by_tier.pro / 100).toFixed(2) : '未记录'}</dd>
        </dl></details>
      </section>
    </div>
    {external ? <section className="panel stack">
      <div className="panel-head"><h2>外部签收</h2>
        <span className={'badge ' + (run.receipt?.eligible ? 'success' : 'warning')}>{run.receipt?.eligible ? '可签收' : '不可签收'}</span></div>
      <dl className="kv"><dt>冻结套件</dt><dd>{run.suite_id ? run.suite_id + ' · v' + run.suite_version : '未使用套件'}</dd>
        <dt>独立样本</dt><dd>{run.independent_samples ?? '未记录'}</dd><dt>响应模型</dt><dd>{run.target_models?.join(' · ') || '未核验'}</dd>
        <dt>响应版本</dt><dd>{run.target_versions?.join(' · ') || '未核验'}</dd><dt>实际来源</dt><dd>{run.target_sources?.join(' · ') || '未核验'}</dd>
        {run.release && <><dt>候选编号</dt><dd>{run.release.candidate_id}</dd><dt>成功请求</dt><dd>{run.release.request_ids.length} 次 · {run.release.models.join(' · ') || '无模型记录'}</dd></>}
        <dt>隔离检查</dt><dd>{run.control ? (run.control.gate ? '通过' : '未通过') + ' · ' + run.control.passed + ' / ' + run.control.total +
          ' 条 · 安全 ' + run.control.safety.passed + ' / ' + run.control.safety.total + ' 条 · 跳过 ' + run.control.skipped + ' 条' : '暂无结果'}</dd></dl>
      {run.control && <button onClick={toggleControl} aria-expanded={openControl}>{openControl ? '收起隔离检查' : '查看隔离检查'}</button>}
      {openControl && <><ReadState {...control} retry={refresh} />{control.data && <pre>{display(control.data)}</pre>}</>}
      {(run.receipt || run.release) && <details><summary>签收与候选证据</summary><pre>{display({ receipt: run.receipt, release: run.release })}</pre></details>}
    </section> : <small>本地隔离检查结果仅用于诊断，不能用于外部版本签收。</small>}
    <details className="panel run-identity"><summary>运行标识与版本指纹</summary>
      <dl className="kv"><dt>运行编号</dt><dd className="mono">{run.id}</dd>
        {run.baseline_id && <><dt>对照基线</dt><dd className="mono">{run.baseline_id}</dd></>}
        <dt>执行引擎</dt><dd>{run.engine_version ?? '未记录'}</dd><dt>裁判规则</dt><dd>{run.rubric_version ?? '未记录'}</dd>
        <dt>用例集合</dt><dd className="mono">{run.dataset_digest ?? '未记录'}</dd>
        <dt>执行次序</dt><dd className="mono">{run.order_digest ?? '未记录'}</dd></dl></details>
    {comparison && <div className="notice info between"><span>与基线 {run.baseline_id?.slice(0, 8)} 相比，通过率变化 {comparison.delta > 0 ? '+' : ''}{Number((comparison.delta * 100).toFixed(2))} 个百分点</span>
      <strong>改善 {improved.size} 条 · 退化 {regressed.size} 条 · 未知 {comparison.unknown.length} 条</strong></div>}
    {comparison?.version_changes?.length ? <details className="panel"><summary>版本差异 · {comparison.version_changes.length} 项</summary>
      <pre>{display(comparison.version_changes)}</pre></details> : null}
    <section className="panel" ref={resultArea} id="result-list">
      <div className="panel-head"><h2>用例矩阵 <small>{read.data ? ordered.length + ' 条' : ''}</small></h2><div className="legend"><span className="badge success">通过 {run.passed}</span>
        <span className="badge danger">失败 {run.failed}</span><span className="badge warning">跳过 {run.skipped}</span></div></div>
      <div className="toolbar"><label className="search"><Search /><input type="search" placeholder="场景、原因或追踪编号" aria-label="搜索运行结果" value={query} onChange={search} /></label>
        <select aria-label="结果维度" value={dimension} onChange={changeDimension}><option value="">全部维度</option>{metricOptions(metrics)}</select>
        <select aria-label="执行结果" value={filter} onChange={changeFilter}><option value="">全部结果</option><option value="fail">失败</option><option value="pass">通过</option>
          <option value="skip">跳过</option><option value="unpassed">失败与跳过</option>{comparison && <><option value="improved">改善</option><option value="regressed">退化</option><option value="unknown">未知</option></>}</select></div>
      <ReadState {...read} retry={refresh} />
      {cells.length ? <><div className="matrix">{cells}</div>
        <div className="table-wrap"><table><thead><tr><th>结果</th><th>场景与原因</th><th>维度</th><th className="num">耗时</th><th>证据</th></tr></thead><tbody>{rows}</tbody></table></div>
        {ordered.length > limit && <button className="link wide" onClick={more}>显示更多结果</button>}</> :
        read.data && <div className="empty">当前没有符合条件的结果</div>}
    </section>
    {trace && <Trace {...props} path={root + '/results/' + encodeURIComponent(trace)} close={close} />}
  </>
}
