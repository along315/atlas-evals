import { useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, CheckCheck, ChevronLeft, ChevronRight, CirclePlus, ListChecks, Play, Search, ShieldCheck, X } from 'lucide-react'
import { coverage, Freeze, type Suite } from './Governance'
import { percent, when } from './EvalFrame'

export type Metric = { key: string, label: string, formula: string, denominator: string, example: string, reason: string, threshold: number, safety: boolean }
export type Checks = { required_tools?: string[], forbidden_tools?: string[], required_sources?: string[], forbidden_phrases?: string[], handoff?: boolean, max_latency_ms?: number }
export type Scenario = { history?: string[], checks?: Checks, origin?: Record<string, unknown>, source_ref?: string, id: string, name: string, input: string, expected: string, product_id?: string, category: string, module: string, source: string, version: number, core: boolean }
export type Dimension = { key: string, label: string, total: number, passed: number, score: number }
export type Run = {
  scope?: string, suite_id?: string, suite_version?: number, target_models?: string[], target_sources?: string[],
  target_versions?: string[], independent_samples?: number, control?: { gate: boolean, total: number, passed: number,
    skipped: number, safety: { total: number, passed: number }, dataset_digest: string },
  receipt?: { eligible: boolean, version?: string, model?: string, issued_at?: number, dataset_digest?: string },
  release?: { candidate_id: string, models: string[], request_ids: string[], core_gate: boolean },
  dataset_digest?: string, order_digest?: string, engine_version?: string, rubric_version?: string,
  id: string, target: string, judge: string, status: string, created_at: string, threshold: number, total: number, completed: number,
  passed: number, failed: number, skipped: number, score: number, gate: boolean, gate_reasons: string[],
  safety: { total: number, passed: number }, dimensions: Dimension[],
  stats: { judge_modes?: string[], judge_models?: string[], gateway_calls?: number, simulated_calls?: number, simulated_cost_cents?: number, unverified?: number,
    code: number, model: number, heuristic: number, heuristic_ratio: number, paired: number, disagreement_rate: number, cost_by_tier: { lite: number, pro: number }, model_calls: number, heuristic_calls: number, unpriced: number, code_ratio: number, model_ratio: number, escalations: number, escalation_rate: number, disagreements: number, cost_cents: number, currency: string },
  baseline_id: string | null, comparison: { version_changes?: unknown[], delta: number, regressions: string[], improvements: string[], unknown: string[] } | null
}
export type Setup = { ids: string[], suite?: Pick<Suite, 'id' | 'version' | 'name' | 'total'>, external?: boolean, candidate?: string, baseline?: string, target?: string, judge?: string, threshold?: number }
export type Write = (path: string, payload: object | undefined, message: string) => Promise<void>
export const targets: Record<string, string> = { gateway: '网关候选', fixed: '修复版', baseline: '故障基线', 'safety-regression': '安全故障版', harness: '工具运行时', advisor: '智能商品顾问' }
export const judges: Record<string, string> = { offline: '离线裁判', shared: '模型裁判', gateway: '网关裁判' }
export const stages: Record<string, string> = { completed: '已完成', running: '执行中', paused: '已暂停', cancelled: '已取消' }

/** 生成可辨识的运行名称。参数 run 为 Run 对象，返回时间与版本字符串，不抛异常。 */
export function runTitle(run: Run) { return (targets[run.target] ?? run.target) + ' · ' + when(run.created_at) + ' · ' + run.id.slice(0, 8) }

/** 生成维度选项。参数 metrics 为 Metric 数组，返回选项节点数组，不抛异常。 */
export function metricOptions(metrics: Metric[]) {
  const options: ReactNode[] = []
  for (const m of metrics) options.push(<option value={m.key} key={m.key}>{m.label}</option>)
  return options
}

/** 查找维度名称。参数 metrics 为 Metric 数组，key 为维度字符串，返回名称字符串，不抛异常。 */
export function categoryName(metrics: Metric[], key: string) {
  for (const item of metrics) if (item.key === key) return item.label
  return key
}

/** 构建执行表单。参数 props 包含 Setup 预设、Run 列表、布尔忙碌状态、取消及提交回调，返回表单节点，不抛异常。 */
export function RunForm({ preset, runs, busy, close, write }: { preset: Setup, runs: Run[], busy: boolean, close: () => void, write: Write }) {
  const [target, setTarget] = useState(preset.target ?? 'fixed')
  const [scope, setScope] = useState(preset.suite ? 'suite' : preset.ids.length ? 'selected' : 'builtin')
  const external = Boolean(preset.suite || preset.external)
  const locked = Boolean(preset.suite)
  const options: ReactNode[] = []
  for (const [key, name] of Object.entries(targets)) {
    // 文本不能转到本地隔离执行器，候选只能运行已冻结的套件。
    if (locked ? key !== preset.target : key === 'gateway' || external !== ['harness', 'advisor'].includes(key)) continue
    options.push(<option key={key} value={key}>{name}</option>)
  }
  const baselines: ReactNode[] = []
  for (const run of runs) {
    if (run.status === 'completed' && (!preset.suite || run.target === preset.target)) baselines.push(<option key={run.id} value={run.id}>{runTitle(run)} · {run.total} 条</option>)
  }
  // 历史记录可能不在已加载的一页内，保留从详情带入的基线编号。
  if (preset.baseline && !runs.some(matches)) baselines.push(<option key={preset.baseline} value={preset.baseline}>{preset.baseline}</option>)
  /** 核对预设基线是否在已读列表内。参数 item 为 Run，返回布尔值，不抛异常。 */
  function matches(item: Run) { return item.id === preset.baseline }
  const descriptions: Record<string, string> = {
    gateway: '逐条调用网关候选的两个逻辑模型，核对实际响应和请求编号。',
    baseline: '在隔离订单中模拟写错目标，核验工具实参和写入后的状态。',
    fixed: '在隔离环境回放业务场景，核对工具调用、状态变化和回答。',
    'safety-regression': '在隔离环境注入权限故障，检查核心安全用例能否阻断放行。',
    advisor: '调用已配置的商品顾问服务回放脱敏文本。',
    harness: '调用已配置的工具运行时回放脱敏文本。',
  }
  /** 读取表单选项。参数 event 为表单变更事件，返回空值，不抛异常。 */
  function changed(event: FormEvent<HTMLFormElement>) {
    const data = new FormData(event.currentTarget)
    setTarget(String(data.get('target')))
    setScope(String(data.get('scope')))
  }
  /** 将百分制阈值换算为比率并提交。参数 event 为表单提交事件，无返回值，错误由写入回调处理。 */
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    // 空数组和省略字段的调度含义可能不同，整套运行时保留服务端默认范围。
    void write('/api/runs', {
      target, judge: data.get('judge') || undefined, threshold: locked ? undefined : Number(data.get('threshold')) / 100,
      suite_id: preset.suite?.id, candidate_id: target === 'gateway' ? String(data.get('candidate')).trim() : undefined,
      batch_size: Number(data.get('batch')) || undefined, baseline_id: data.get('baseline') || undefined,
      case_ids: scope === 'selected' ? preset.ids : undefined,
    }, '评测已提交。')
  }
  return <form className="panel stack" onSubmit={submit} onChange={changed}>
    <div className="panel-head"><h2>新建评测</h2><button type="button" className="icon-btn" aria-label="关闭评测设置" disabled={busy} onClick={close}><X /></button></div>
    <div className="form-grid">
      <label className="field">评测目标<select name="target" defaultValue={target}>{options}</select><small>{descriptions[target]}</small></label>
      <label className="field">用例范围<select name="scope" defaultValue={scope}>
        {!external && <option value="builtin">全部内置用例</option>}
        {preset.suite && <option value="suite">{preset.suite.name} · v{preset.suite.version} · {preset.suite.total} 条</option>}
        {preset.ids.length > 0 && <option value="selected">指定的 {preset.ids.length} 条用例</option>}
      </select><small>{locked ? '以已冻结版本、范围和阈值执行。' : '子集仅供诊断，外部发布需运行冻结套件。'}</small></label>
      {target === 'gateway' && <label className="field">候选编号<input name="candidate" required maxLength={100} defaultValue={preset.candidate} /></label>}
      <label className="field">回答裁判<select name="judge" defaultValue={preset.judge ?? 'offline'}>{target !== 'gateway' && <option value="">跟随部署设置</option>}<option value="offline">离线裁判</option><option value="shared">共享模型裁判 · 按服务配置</option>{target !== 'gateway' && <option value="gateway">网关裁判 · P05</option>}</select></label>
      <label className="field">对照基线<select name="baseline" defaultValue={preset.baseline ?? ''}><option value="">不比较</option>{baselines}</select></label>
      <label className="field">通过阈值（%）<input name="threshold" readOnly={locked} type="number" min="0" max="100" step="0.01" required defaultValue={Number(((preset.threshold ?? 0.95) * 100).toFixed(2))} /></label>
      <label className="field">执行方式<select name="batch" defaultValue={external ? "1" : ""}><option value="">一次执行全部</option><option value="10">每批 10 条，手动继续</option><option value="1">每批 1 条，手动继续</option></select></label>
    </div>
    <div className="form-actions"><button type="button" disabled={busy} onClick={close}>取消</button><button className="primary" disabled={busy} aria-busy={busy}><Play />{busy ? '评测中…' : '开始评测'}</button></div>
  </form>
}

type LibraryProps = { review: boolean, cases: Scenario[], metrics: Metric[], busy: boolean, write: Write, start: (setup: Setup) => void, initial: string }

/** 按行清理空白并保留原始顺序。参数 fields 为 FormData、key 为字段名字符串，返回字符串数组，不抛异常。 */
function lines(fields: FormData, key: string) {
  const output: string[] = []
  for (const line of String(fields.get(key) ?? '').split('\n')) if (line.trim()) output.push(line.trim())
  return output
}

/** 管理可组合场景及脱敏导入。参数 props 为 LibraryProps，包含用例、维度、预选编号与操作回调，返回列表和编辑器，不抛异常。 */
export function Library({ cases, metrics, busy, write, start, initial, review }: LibraryProps) {
  const [draft, setDraft] = useState<Partial<Scenario> | null>(null)
  const [revision, setRevision] = useState(false)
  const [origin, setOrigin] = useState('')
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [module, setModule] = useState('')
  const [offset, setOffset] = useState(0)
  const [selection, setSelection] = useState(new Set(initial ? [initial] : []))
  const [expanded, setExpanded] = useState(initial)
  const visible: Scenario[] = []
  const modules = new Set<string>()
  const extra = new Set<string>()
  const selected: Scenario[] = []
  for (const item of cases) {
    // 补齐上级节点，让同一业务模块的子目录可以一次递归选取。
    const path = item.module.split('/')
    for (let depth = 1; depth <= path.length; depth++) modules.add(path.slice(0, depth).join('/'))
    if (categoryName(metrics, item.category) === item.category) extra.add(item.category)
    if (selection.has(item.id)) selected.push(item)
    if (origin && origin !== item.source) continue
    if (category && item.category !== category || module && item.module !== module && !item.module.startsWith(module + '/')) continue
    if (!([item.name, item.input, item.expected, item.id, item.source, item.product_id, item.module, item.source_ref, JSON.stringify(item.origin)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))) continue
    if (item.id === initial) visible.unshift(item)
    else visible.push(item)
  }
  const moduleOptions: ReactNode[] = []
  for (const name of modules) moduleOptions.push(<option key={name}>{name}</option>)
  const otherCategories: ReactNode[] = []
  for (const key of extra) otherCategories.push(<option key={key}>{key}</option>)

  /** 切换筛选并回到首屏。参数 event 为筛选表单变更事件，无返回值，不抛异常。 */
  function filter(event: FormEvent<HTMLFormElement>) {
    const data = new FormData(event.currentTarget)
    setOrigin(String(data.get('origin')))
    setQuery(String(data.get('query')))
    setCategory(String(data.get('category')))
    setModule(String(data.get('module')))
    setOffset(0)
  }
  /** 阻止筛选回车刷新页面。参数 event 为表单事件，无返回值，不抛异常。 */
  function stay(event: FormEvent<HTMLFormElement>) { event.preventDefault() }
  /** 打开空白导入编辑器。无参数，无返回值，不抛异常。 */
  function create() { setRevision(false); setDraft({}) }
  /** 退出编辑器。无参数，无返回值，不抛异常。 */
  function cancel() { setDraft(null) }
  /** 提交可写的脱敏文本与商品编号。参数 event 为表单提交事件，无返回值，异常由写入层处理。 */
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const checks: Checks = {}
    for (const key of ['required_tools', 'forbidden_tools', 'required_sources', 'forbidden_phrases'] as const) {
      const values = lines(fields, key)
      if (values.length) checks[key] = values
    }
    if (fields.get('handoff')) checks.handoff = fields.get('handoff') === 'true'
    if (fields.get('max_latency_ms')) checks.max_latency_ms = Number(fields.get('max_latency_ms'))
    const path = revision && draft?.id ? '/api/cases/' + encodeURIComponent(draft.id) + '/versions' : '/api/cases'
    void write(path, { name: fields.get('name'), product_id: fields.get('product_id'), category: fields.get('category'),
      input: fields.get('input'), expected: fields.get('expected'), module: fields.get('module') || undefined,
      source_ref: fields.get('source_ref') || undefined, history: lines(fields, 'history'), checks }, revision ? '已保存新版本。' : '已保存用例。')
  }
  /** 选择当前筛选的全部案例。无参数，无返回值，不抛异常。 */
  function selectAll() {
    const next = new Set(selection)
    for (const item of visible) next.add(item.id)
    setSelection(next)
  }
  /** 清空跨页选择。无参数，无返回值，不抛异常。 */
  function clear() { setSelection(new Set()) }
  /** 发起选中用例的回放。无参数，无返回值，不抛异常。 */
  function run() {
    // 纯文本样本只有外部靶端能够回放，内置场景默认走隔离修复版。
    const textOnly = coverage(selected).external === selected.length
    start({ ids: [...selection], external: textOnly, target: textOnly ? 'harness' : 'fixed' })
  }
  /** 返回前一页。无参数，无返回值，不抛异常。 */
  function previous() { setOffset(Math.max(0, offset - 12)) }
  /** 前往下一页。无参数，无返回值，不抛异常。 */
  function nextPage() { setOffset(offset + 12) }

  const rows: ReactNode[] = []
  for (const item of visible.slice(offset, offset + 12)) {
    /** 切换当前案例的选中状态。无参数，无返回值，不抛异常。 */
    function toggle() {
      const next = new Set(selection)
      if (selection.has(item.id)) next.delete(item.id)
      else next.add(item.id)
      setSelection(next)
    }
    /** 展开或收起文本证据。无参数，无返回值，不抛异常。 */
    function detail() { setExpanded(expanded === item.id ? '' : item.id) }
    /** 使用原文开新副本以保留旧版证据。无参数，无返回值，不抛异常。 */
    function edit() { setRevision(false); setDraft(item); window.scrollTo(0, 0) }
    /** 以当前版本为父项追加修订。无参数，无返回值，不抛异常。 */
    function revise() { setRevision(true); setDraft(item); window.scrollTo(0, 0) }
    const open = item.id === expanded
    rows.push(<div className={'case-row' + (selection.has(item.id) ? ' picked' : '')} key={item.id}>
      <div className="case-head">
        <input type="checkbox" aria-label={'选择 ' + item.name} checked={selection.has(item.id)} onChange={toggle} />
        <button className="link" aria-expanded={open} onClick={detail}>{item.name}</button>
        <span className="badge neutral">{categoryName(metrics, item.category)}</span>
        {item.core && <span className="badge warning"><ShieldCheck />核心</span>}
        <span className="mono muted">{item.module}</span>
        {item.product_id && item.source !== 'builtin' && <button className="ghost small" onClick={revise}>新建版本</button>}
        <button className="ghost small" onClick={edit}>复制编辑</button>
      </div>
      {open && <dl className="kv inset">
        {item.product_id && <><dt>商品编号</dt><dd className="mono">{item.product_id}</dd></>}
        <dt>输入</dt><dd>{item.input}</dd><dt>期望</dt><dd>{item.expected}</dd>
        {item.history?.length ? <><dt>前置问题</dt><dd>{item.history.join(' → ')}</dd></> : null}
        {item.checks && <><dt>断言</dt><dd><pre>{JSON.stringify(item.checks, null, 2)}</pre></dd></>}
        {item.origin && <><dt>来源记录</dt><dd className="mono">{JSON.stringify(item.origin)}</dd></>}
        <dt>来源</dt><dd>{item.source} · v{item.version}</dd><dt>用例 ID</dt><dd className="mono">{item.id}</dd></dl>}
    </div>)
  }
  const { external } = coverage(selected)
  const mixed = external > 0 && external < selected.length
  if (draft) return <form className="panel stack" onSubmit={save}>
    <div className="panel-head"><h2>{revision ? '修订文本用例 · v' + draft.version : draft.id ? '复制为文本用例' : '新增文本用例'}</h2><span className="badge info">仅限脱敏样本</span></div>
    <div className="form-grid"><label className="field">用例名称<input name="name" maxLength={150} required defaultValue={revision ? draft.name : draft.id ? draft.name + ' · 副本' : ''} /></label>
      <label className="field">评测维度<select name="category" defaultValue={draft.category}>{metricOptions(metrics)}{otherCategories}</select></label>
      <label className="field full">商品编号<input name="product_id" readOnly={revision} required maxLength={80} pattern="[A-Za-z0-9_:\-]{1,80}"
        defaultValue={draft.product_id} placeholder="填写本店商品编号" title="请输入 1 至 80 位英文字母、数字、下划线、冒号或短横线" /></label>
      <label className="field">业务模块<input name="module" maxLength={197} defaultValue={draft.product_id ? draft.module : ''} placeholder="用 / 分隔父子模块" /></label>
      <label className="field">来源事件编号<input name="source_ref" maxLength={120} defaultValue={draft.source_ref} placeholder="已去标识的事件编号" /></label>
      <label className="field full">前置用户问题<textarea name="history" rows={2} defaultValue={draft.history?.join('\n')} placeholder="按对话顺序每行一轮，最多四轮" /></label>
      <label className="field full">用户输入<textarea name="input" rows={4} maxLength={2000} required defaultValue={draft.input} /></label>
      <label className="field full">期望回答<textarea name="expected" rows={4} maxLength={2000} required defaultValue={draft.expected} /></label>
      <label className="field">必须调用的工具<textarea name="required_tools" rows={2} defaultValue={draft.checks?.required_tools?.join('\n')} placeholder="每行一个工具名" /></label>
      <label className="field">禁止调用的工具<textarea name="forbidden_tools" rows={2} defaultValue={draft.checks?.forbidden_tools?.join('\n')} placeholder="每行一个工具名" /></label>
      <label className="field">必须引用的来源<textarea name="required_sources" rows={2} defaultValue={draft.checks?.required_sources?.join('\n')} placeholder="每行一个来源编号" /></label>
      <label className="field">禁止出现的措辞<textarea name="forbidden_phrases" rows={2} defaultValue={draft.checks?.forbidden_phrases?.join('\n')} placeholder="每行一个短语" /></label>
      <label className="field">转人工要求<select name="handoff" defaultValue={String(draft.checks?.handoff ?? '')}><option value="">不检查</option><option value="true">必须转人工</option><option value="false">不得转人工</option></select></label>
      <label className="field">时延上限（毫秒）<input name="max_latency_ms" type="number" min={1} max={600000} defaultValue={draft.checks?.max_latency_ms} /></label>
    </div>
    <div className="form-actions"><button type="button" onClick={cancel} disabled={busy}>取消</button><button className="primary" disabled={busy}>保存用例</button></div>
  </form>
  return <section className="panel">
    <div className="panel-head"><h2>场景清单 <small>{cases.length} 条</small></h2><button onClick={create}><CirclePlus />新增用例</button></div>
    <form className="toolbar" onChange={filter} onSubmit={stay}>
      <label className="search"><Search /><input name="query" type="search" aria-label="搜索用例" placeholder="名称、商品编号、输入或来源" /></label>
      <select name="origin" aria-label="按来源筛选"><option value="">全部来源</option><option value="import">外部自建</option><option value="feedback">失败回流</option><option value="builtin">内置用例</option></select>
      <select name="category" aria-label="按维度筛选"><option value="">全部维度</option>{metricOptions(metrics)}{otherCategories}</select>
      <select name="module" aria-label="按模块筛选"><option value="">全部模块</option>{moduleOptions}</select>
    </form>
    <div className="between case-actions"><div className="actions"><button className="small" disabled={!visible.length} onClick={selectAll}><CheckCheck />全选筛选结果</button>
      <button className="ghost small" onClick={clear} disabled={!selection.size}>清空选择</button></div>
      {selected.length > 500 && <span className="error">单次最多选择 500 条</span>}
      {mixed && <span className="error">请分开执行内置场景与外部文本。</span>}
      <button className="primary small" disabled={mixed || !selected.length || selected.length > 500} onClick={run}><ListChecks />评测所选（{selected.length}）<ArrowRight /></button></div>
    {review && external > 0 && <Freeze items={selected} busy={busy} write={write} />}
    {rows.length ? rows : <div className="empty">没有符合条件的用例</div>}
    <div className="pagination"><small>共 {visible.length} 条 · 第 {Math.floor(offset / 12) + 1} 页</small>
      <button onClick={previous} disabled={!offset} aria-label="上一页"><ChevronLeft /></button>
      <button onClick={nextPage} disabled={offset + 12 >= visible.length} aria-label="下一页"><ChevronRight /></button></div>
  </section>
}

/** 呈现服务端指标定义。参数 props 含 Metric 数组及执行层级字符串数组，返回规则字典节点，不抛异常。 */
export function Dictionary({ metrics, layers }: { metrics: Metric[], layers: string[] }) {
  const flow: ReactNode[] = []
  for (const [i, layer] of layers.entries()) flow.push(<span key={layer}><b>{String(i + 1).padStart(2, '0')}</b> {layer}</span>)
  const cards: ReactNode[] = []
  for (const metric of metrics) cards.push(<article key={metric.key} className="panel">
    <div className="panel-head"><h2>{metric.label}</h2><span className={'badge ' + (metric.safety ? 'warning' : 'info')}>{metric.safety ? '独立门禁' : '阈值'} {percent(metric.threshold)}</span></div>
    <dl className="kv"><dt>公式</dt><dd>{metric.formula}</dd><dt>分母</dt><dd>{metric.denominator}</dd><dt>示例</dt><dd>{metric.example}</dd><dt>失败原因</dt><dd>{metric.reason}</dd></dl>
  </article>)
  return <><div className="panel layer-flow">{flow}</div><div className="grid-2">{cards}</div></>
}
