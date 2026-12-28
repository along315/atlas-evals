import { useRef, useState, type ChangeEvent, type ReactNode } from 'react'
import { Archive, Bug, ArrowRight, BookOpen, ChartNoAxesCombined, History, LibraryBig, Plus, X, GitCompareArrows } from 'lucide-react'
import { api, type User } from './api'
import { EvalFrame, explain, percent, ReadState, useRead, useCollection, when, type Page } from './EvalFrame'
import { Dictionary, Library, RunForm, stages, targets, judges, type Metric, type Run, type Scenario, type Setup } from './EvalCases'
import { Preflight, Report } from './EvalReport'
import { Suites, Badcases } from './Governance'
import { ModelCheck } from './ModelCheck'
import './atlas.css'
import './product.css'

const pages: Page[] = [
  { name: '评测报告', icon: ChartNoAxesCombined, description: '核对各维度的执行结果，追踪失败原因与安全门禁。' },
  { name: '用例库', icon: LibraryBig, description: '从内置场景和脱敏样本中选取需要回放的用例。' },
  { name: '评测套件', icon: Archive, description: '按冻结的场景版本回放外部服务，分别核对目标响应与本地隔离检查。' },
  { name: '失败回流', icon: Bug, description: '提取反复失败的样本，查看最近证据并固化回归用例。' },
  { name: '运行历史', icon: History, description: '查看不同版本的执行进度、通过率与放行记录。' },
  { name: '模型对照', icon: GitCompareArrows, description: '用同一问题和已审事实验证基础模型、监督微调与偏好对齐的实际输出。' },
  { name: '指标字典', icon: BookOpen, description: '七个计分维度与独立安全门禁，按执行层级核对判定口径。' },
]
const [report, library, suites, failures, history, models, dictionary] = pages

/** 列出可回看的评测。参数 props 包含 Run 数组及选择运行的回调，返回筛选表格节点，不抛异常。 */
function Runs({ runs, select }: { runs: Run[], select: (id: string) => void }) {
  const [filter, setFilter] = useState('')
  /** 更新执行状态筛选。参数 event 为下拉框变更事件，无返回值，不抛异常。 */
  function change(event: ChangeEvent<HTMLSelectElement>) { setFilter(event.target.value) }
  const rows: ReactNode[] = []
  for (const run of runs) {
    if (filter && filter !== run.status) continue
    /** 切到此行报告。无参数，无返回值，不抛异常。 */
    function open() { select(run.id) }
    rows.push(<tr key={run.id}><td><strong>{targets[run.target]}</strong><br /><small className="mono">{run.id.slice(0, 8)}</small></td>
      <td>{when(run.created_at)}</td><td>{stages[run.status]} · {run.completed}/{run.total}</td><td className="num">{run.completed && run.total > run.safety.total ? percent(run.score) : '—'}</td>
      <td><span className={'badge ' + (run.gate ? 'success' : run.status === 'completed' ? 'danger' : 'neutral')}>{run.gate ? '通过' : '未通过'}</span><br /><small>{run.receipt?.eligible ? '可签收' : '未签收'}</small></td>
      <td><button className="link" onClick={open}>查看报告<ArrowRight /></button></td></tr>)
  }
  return <section className="panel"><div className="panel-head"><h2>运行记录 <small>{rows.length} 次</small></h2>
    <div className="actions"><select aria-label="运行状态" value={filter} onChange={change}><option value="">全部状态</option><option value="completed">已完成</option>
      <option value="paused">已暂停</option><option value="running">执行中</option><option value="cancelled">已取消</option></select></div></div>
    {rows.length ? <div className="table-wrap"><table><thead><tr><th>目标与编号</th><th>发起时间</th><th>执行进度</th><th className="num">通过率</th><th>门禁</th><th>操作</th></tr></thead><tbody>{rows}</tbody></table></div>
      : <div className="empty">暂无符合条件的运行记录</div>}</section>
}

/**
 * 组织评测工作区并在成功写入后回读服务端快照。
 * @param props 含已验证 User 身份的对象。
 * @returns 智能体评测产品的 React 节点。
 * @throws 无，接口异常保留当前表单并显示错误。
 */
export default function Product({ user }: { user: User }) {
  const [page, setPage] = useState(report)
  const [version, setVersion] = useState(0)
  const [runId, setRunId] = useState('')
  const [suiteId, setSuiteId] = useState('')
  const [traceId, setTraceId] = useState('')
  const [caseId, setCaseId] = useState('')
  const [setup, setSetup] = useState<Setup | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ message: string, error?: boolean }>()
  const lock = useRef(false)
  const request = useRef<{ body: string, key: string } | null>(null)
  const allowed = ['admin', 'reviewer', 'operator', 'service'].includes(user.role)
  const metrics = useRead<{ items: Metric[], layers: string[] }>(allowed ? '/api/metrics' : '', version)
  const scenarios = useCollection<Scenario>(allowed ? '/api/cases' : '', version, 500)
  const runs = useCollection<Run>(allowed ? '/api/runs' : '', version, 50)
  const currentId = runId || runs.data?.items[0]?.id
  const current = useRead<Run>(currentId && page === report && !setup ? '/api/runs/' + encodeURIComponent(currentId) : '', version)
  const error = metrics.error || scenarios.error || runs.error || current.error
  const pending = metrics.pending || scenarios.pending || runs.pending || current.pending

  /** 隐藏提示。无参数，无返回值，不抛异常。 */
  function dismiss() { setNotice(undefined) }
  /** 刷新服务端数据。无参数，无返回值，不抛异常。 */
  function refresh() { if (!lock.current) { dismiss(); setVersion(version + 1) } }
  /** 切换功能页。参数 next 为 Page 对象，无返回值，不抛异常。 */
  function select(next: Page) { if (!lock.current) { dismiss(); setPage(next); setSetup(null); setCaseId('') } }
  /** 查看历史。无参数，无返回值，不抛异常。 */
  function viewHistory() { select(history) }
  /** 查看指定运行。参数 id 为运行编号、trace 为可选追踪编号字符串，无返回值，不抛异常。 */
  function view(id: string, trace = '') { if (lock.current) return; select(report); setTraceId(trace); setRunId(id); window.scrollTo(0, 0) }
  /** 进入用例库。无参数，无返回值，不抛异常。 */
  function chooseCases() { select(library) }
  /** 载入评测设置。参数 preset 为 Setup 对象，无返回值，不抛异常。 */
  function start(preset: Setup) { if (lock.current) return; dismiss(); setTraceId(''); setSetup(preset); window.scrollTo(0, 0) }
  /** 新建整套运行。无参数，无返回值，不抛异常。 */
  function create() { start({ ids: [] }) }
  /** 登记当前受审内置清单。无参数，无返回值，接口异常在工作区展示。 */
  function syncCatalog() { void write('/api/catalog/sync', undefined, '已同步本店内置用例。') }
  /** 退出评测设置。无参数，无返回值，不抛异常。 */
  function close() { dismiss(); setSetup(null) }

  /** 提交一次评测变更。参数 path 为路径字符串、payload 为可选请求对象、message 为成功提示字符串，返回 Promise<void>，异常在页面显示。 */
  async function write(path: string, payload: object | undefined, message: string) {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    dismiss()
    try {
      const body = JSON.stringify(payload)
      const headers = new Headers()
      if (path === '/api/runs' && body) {
        // 网络异常时复用相同计划的键，避免重试创建第二个计费任务。
        if (request.current?.body !== body) request.current = { body, key: crypto.getRandomValues(new Uint32Array(4)).join('-') }
        headers.set('Idempotency-Key', request.current.key)
      }
      const result = await api<{ id: string, total?: number }>(path, { method: 'POST', body, headers })
      request.current = null
      // 固化与导入均生成场景编号，其余操作返回运行编号；回读时保持定位。
      if (path === '/api/catalog/sync') {
        message = '已同步本店内置用例，共 ' + result.total + ' 条。'
        setCaseId('')
      } else if (path === '/api/suites') {
        setSuiteId(result.id)
        setPage(suites)
      } else if (path.endsWith('/feedback') || path === '/api/cases' || path.endsWith('/versions')) {
        setCaseId(result.id)
        setPage(library)
      } else {
        setTraceId('')
        setRunId(result.id)
        setPage(report)
      }
      setNotice({ message })
      setSetup(null)
      setVersion(version + 1)
      window.scrollTo(0, 0)
    } catch (reason) {
      setNotice({ message: explain(reason), error: true })
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  const controls = { busy, write, start, refresh, version, error: notice?.error ? notice.message : undefined }
  return <EvalFrame user={user} pages={pages} page={page} select={select} refresh={refresh}
    mode={page === models ? '训练服务' : setup ? '评测设置' : !current.data ? '评测工作区' :
      current.data.judge !== 'offline' ? judges[current.data.judge] ?? current.data.judge :
      ['advisor', 'harness', 'gateway'].includes(current.data.target) ? '外部回放' : '离线评测'}
    actions={allowed && !setup && page !== dictionary && page !== models && page !== suites && page !== failures && <div className="actions">
      {user.role === 'admin' && (page === library || (page === report && !currentId)) &&
        <button onClick={syncCatalog} disabled={busy}>同步内置用例</button>}
      <button className="primary" disabled={busy || !runs.data} onClick={create}><Plus />新建评测</button></div>}>
    {!allowed && <div className="notice warning">当前角色没有评测权限，请使用运营、审核或管理员账号。</div>}
    {notice && <div className={'notice between frame-flash ' + (notice.error ? 'danger' : 'success')} role={notice.error ? 'alert' : 'status'}>
      <span>{notice.message}</span><button className="icon-btn" aria-label="关闭提示" onClick={dismiss}><X /></button></div>}
    <ReadState error={error} pending={pending} retry={refresh} />
    {(page === library || (page === report && !currentId)) && !setup && scenarios.loadMore}
    {(page === history || setup) && runs.loadMore}
    {metrics.data && scenarios.data && runs.data && !pending && !error && (setup ?
      <RunForm preset={setup} runs={runs.data.items} busy={busy} write={write} close={close} /> :
      page === report ? current.data ? <Report initialTrace={traceId} key={current.data.id} {...controls} run={current.data} metrics={metrics.data.items} history={viewHistory} /> :
        <Preflight chooseCases={chooseCases} partial={scenarios.partial} metrics={metrics.data.items} cases={scenarios.data.items} start={start} /> :
      page === library ? <Library review={user.role === 'admin' || user.role === 'reviewer'} metrics={metrics.data.items} cases={scenarios.data.items} initial={caseId} {...controls} /> :
      page === suites ? <Suites {...controls} library={chooseCases} selected={suiteId} /> :
      page === failures ? <Badcases {...controls} metrics={metrics.data.items} view={view} /> :
      page === models ? <ModelCheck version={version} refresh={refresh} /> : page === history ? <Runs runs={runs.data.items} select={view} /> : <Dictionary metrics={metrics.data.items} layers={metrics.data.layers} />)}
  </EvalFrame>
}
