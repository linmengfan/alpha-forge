import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, RefreshCw } from 'lucide-react'
import { PageHeader } from '@/components/PageHeader'
import { Modal } from '@/components/Modal'
import { SectorFundNetwork, flowMoney, type FlowNode } from '@/components/SectorFundNetwork'
import { cn } from '@/lib/cn'

const root = '/api/shared-stock/sector-flow'

async function read<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { cache: 'no-store', ...init })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(typeof body.detail === 'string' ? body.detail : '请求失败')
  }
  return response.json()
}

type Period = 'LIVE' | 'AM' | 'PM' | 'DAY'
type FlowView = {
  date: string
  period: Period
  schedule: string
  graph: { info: { id: string; date: string; period: Period; status: string; source: string; capturedAt: string; expected: number; valid: number; warning: string; definition: string }; nodes: FlowNode[]; edges: unknown[] } | null
  interpretation: { label: string; inflowSectors: string[]; outflowSectors: string[]; basis: string[]; limitation: string; changes: { name: string; direction: string; morningNetYuan: number; afternoonNetYuan: number }[] } | null
  breadth: { name: string; inflowStocks: number; flowValid: number; risingStocks: number; priceValid: number; jointPositiveStocks: number; expected: number; netYuan: number | null; note: string }[]
  history: { id: string; status: string; capturedAt: string; error?: string | null }[]
}
type MemberPage = { items: { code: string; name: string; price: number | null; changePct: number | null; netYuan: number | null; amountYuan: number | null; quoteTime: string | null; gap: string | null }[]; total: number }
type Catalog = { items: { code: string; name: string }[]; job: { id: string; status: string; rowCount: number; error: string | null } }
type HistReport = {
  code: string; name: string; savedFrom: string | null; savedTo: string | null; savedRows: number
  includedDays: number; inflowDays: number; outflowDays: number; netYuan: number | null
  daily: { date: string; status: string; netYuan: number | null }[]
  sequence: { text: string }; job: { status: string; error: string | null }; warning: string
}
type RangeReport = {
  warning: string; savedDays: number
  sectors: { node: FlowNode; includedDays: number; inflowDays: number; outflowDays: number; sequence?: { text: string }; daily: { date: string; netYuan: number | null; status: string }[] }[]
}

const periods: Record<Period, string> = { LIVE: '盘中累计', AM: '上午', PM: '下午独立', DAY: '全天' }
const pct = (n: number | null | undefined) => (n == null ? '—' : `${n.toFixed(2)}%`)
const localYmd = (d: Date) => {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}
const today = () => localYmd(new Date())
const daysAgo = (n: number) => {
  const d = new Date()
  d.setDate(d.getDate() - n)
  return localYmd(d)
}
const dateInputClass = 'rounded-btn border border-border bg-elevated px-2 py-1 text-foreground [color-scheme:dark]'

function HistoryBars({ daily }: { daily: { date: string; status: string; netYuan: number | null }[] }) {
  const values = daily.map(d => d.netYuan).filter((v): v is number => v != null)
  const max = Math.max(1, ...values.map(Math.abs))
  return (
    <div className="overflow-x-auto rounded-card border border-border bg-elevated p-3">
      <div className="flex h-48 items-end gap-px" style={{ minWidth: Math.max(480, daily.length * 6) }}>
        {daily.map(d => {
          const v = d.netYuan
          if (v == null || d.status === 'MISSING') {
            return <div key={d.date} className="flex w-1.5 flex-1 flex-col items-center justify-center text-[8px] text-muted" title={`${d.date} 缺失`}>×</div>
          }
          const h = Math.max(2, (Math.abs(v) / max) * 100)
          return (
            <div key={d.date} className="flex w-1.5 flex-1 flex-col justify-end" title={`${d.date} ${flowMoney(v)}`}>
              <div className={cn('mx-auto w-full rounded-t', v >= 0 ? 'bg-bull' : 'bg-bear')} style={{ height: `${h}%` }} />
            </div>
          )
        })}
      </div>
      <p className="mt-2 text-xs text-muted">红柱净流入，绿柱净流出；叉号为缺失。单位亿元。</p>
    </div>
  )
}

function DayPanel() {
  const qc = useQueryClient()
  const [date, setDate] = useState(today)
  const [period, setPeriod] = useState<Period>('DAY')
  const [id, setId] = useState<string | undefined>()
  const [selected, setSelected] = useState<{ id: string; name: string; key: string } | null>(null)
  const [memberPage, setMemberPage] = useState(1)

  const view = useQuery({
    queryKey: ['sector-flow', date, period, id],
    queryFn: ({ signal }) => read<FlowView>(`${root}?day=${date}&period=${period}${id ? `&id=${encodeURIComponent(id)}` : ''}`, { signal }),
    refetchInterval: 15000,
  })
  const members = useQuery({
    queryKey: ['sector-flow-members', selected?.id, selected?.key, memberPage],
    queryFn: ({ signal }) => read<MemberPage>(`${root}/members?id=${encodeURIComponent(selected!.id)}&sectorKey=${encodeURIComponent(selected!.key)}&page=${memberPage}`, { signal }),
    enabled: !!selected,
  })
  const capture = useMutation({
    mutationFn: () => read<{ id: string; status: string; reused: boolean }>(`${root}/capture?period=${period === 'PM' ? 'LIVE' : period}`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sector-flow'] }),
  })

  const graph = view.data?.graph
  const analysis = view.data?.interpretation

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <input type="date" value={date} onChange={e => { setDate(e.target.value); setId(undefined) }} className={dateInputClass} />
        {(Object.keys(periods) as Period[]).map(p => (
          <button key={p} aria-pressed={period === p} className={cn('rounded-btn px-2 py-1', period === p ? 'bg-accent/15 text-accent' : 'text-muted hover:text-foreground')} onClick={() => { setPeriod(p); setId(undefined) }}>
            {periods[p]}
          </button>
        ))}
        <button className="inline-flex items-center gap-1 rounded-btn border border-border px-2 py-1 hover:text-accent" onClick={() => view.refetch()}>
          <RefreshCw className={cn('h-3.5 w-3.5', view.isFetching && 'animate-spin')} /> 刷新
        </button>
        <button
          className="inline-flex items-center gap-1 rounded-btn bg-accent px-3 py-1 text-accent-foreground disabled:opacity-50"
          disabled={capture.isPending || period === 'PM'}
          onClick={() => capture.mutate()}
          title={period === 'PM' ? '下午由全天减上午自动差分' : '采集当前资金'}
        >
          {capture.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          采集当前资金
        </button>
        <select className="rounded-btn border border-border bg-elevated px-2 py-1" value={id || 'latest'} onChange={e => setId(e.target.value === 'latest' ? undefined : e.target.value)}>
          <option value="latest">最新已保存快照</option>
          {(view.data?.history || []).map(h => (
            <option key={h.id} value={h.id} disabled={['RUNNING', 'FAILED'].includes(h.status)}>
              {h.capturedAt?.slice(0, 19) || h.id} · {h.status}
            </option>
          ))}
        </select>
      </div>
      <p className="text-xs text-muted">{view.data?.schedule}</p>
      {capture.error && <p className="text-sm text-amber-500">{(capture.error as Error).message}</p>}
      {view.error && <p className="text-sm text-danger">{(view.error as Error).message}</p>}
      {view.isLoading && !view.data ? (
        <p className="flex items-center gap-2 text-sm text-muted"><Loader2 className="h-4 w-4 animate-spin" /> 加载资金网图…</p>
      ) : !graph ? (
        <p className="rounded-card border border-border bg-surface p-6 text-sm text-muted">该日期和时段尚无已保存的资金数据。可点击「采集当前资金」。盘后将优先用共用库收盘报价汇总。</p>
      ) : (
        <>
          <div className="flex flex-wrap gap-6 text-sm">
            <div><div className="text-xs text-muted">行情日期 / 时段</div><div>{graph.info.date} · {periods[graph.info.period]}</div></div>
            <div><div className="text-xs text-muted">资金有效股票</div><div>{graph.info.valid}/{graph.info.expected}</div></div>
            <div><div className="text-xs text-muted">来源</div><div className="truncate max-w-[240px]">{graph.info.source}</div></div>
          </div>
          {graph.info.warning && <p className="text-xs text-amber-500">{graph.info.warning}</p>}
          {analysis && (
            <section className="rounded-card border border-border bg-surface p-4 space-y-2">
              <h3 className="text-sm font-semibold">资金偏向哪里 · {analysis.label}</h3>
              <p className="text-sm"><span className="text-bull">净流入：</span>{analysis.inflowSectors.join('、') || '暂无'}</p>
              <p className="text-sm"><span className="text-bear">净流出：</span>{analysis.outflowSectors.join('、') || '暂无'}</p>
              {analysis.basis.map((t, i) => <p key={i} className="text-xs text-muted">{t}</p>)}
              <p className="text-xs text-muted">{analysis.limitation}</p>
            </section>
          )}
          <section className="rounded-card border border-border bg-surface p-4">
            <h3 className="mb-2 text-sm font-semibold">净流出 / 净流入方向</h3>
            <SectorFundNetwork
              nodes={graph.nodes}
              onSelect={node => {
                setMemberPage(1)
                setSelected({ id: graph.info.id, name: node.name, key: node.key })
              }}
            />
          </section>
          {!!view.data?.breadth?.length && (
            <section className="rounded-card border border-border bg-surface p-4 overflow-x-auto">
              <h3 className="mb-2 text-sm font-semibold">行业内部参与情况</h3>
              <table className="w-full min-w-[720px] text-left text-xs">
                <thead className="text-muted"><tr><th className="py-1">行业</th><th>上涨</th><th>流入</th><th>同向上涨且流入</th><th>主力净额</th></tr></thead>
                <tbody>
                  {view.data.breadth.slice(0, 20).map(r => (
                    <tr key={r.name} className="border-t border-border">
                      <td className="py-1.5">{r.name}</td>
                      <td>{r.risingStocks}/{r.priceValid}</td>
                      <td>{r.inflowStocks}/{r.flowValid}</td>
                      <td>{r.jointPositiveStocks}/{r.expected}</td>
                      <td className="font-mono">{flowMoney(r.netYuan)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}
          <section className="rounded-card border border-border bg-surface p-4 overflow-x-auto">
            <h3 className="mb-2 text-sm font-semibold">全部板块资金</h3>
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="text-muted"><tr><th className="py-1">板块</th><th>主力净额</th><th>涨跌中位</th><th>流入/流出</th><th>覆盖</th></tr></thead>
              <tbody>
                {[...graph.nodes].sort((a, b) => (b.netYuan ?? -Infinity) - (a.netYuan ?? -Infinity)).map(n => (
                  <tr key={n.key} className="border-t border-border">
                    <td className="py-1.5"><button className="text-accent" onClick={() => { setMemberPage(1); setSelected({ id: graph.info.id, name: n.name, key: n.key }) }}>{n.name}</button></td>
                    <td className="font-mono">{flowMoney(n.netYuan)}</td>
                    <td>{pct(n.medianChangePct)}</td>
                    <td>{n.inflowStocks ?? 0}/{n.outflowStocks ?? 0}</td>
                    <td>{n.valid}/{n.expected} · {pct(n.coveragePct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 text-xs text-muted">{graph.info.definition}</p>
          </section>
        </>
      )}
      {selected && (
        <Modal onClose={() => setSelected(null)} ariaLabel={`${selected.name} 个股资金`} panelClassName="max-h-[86vh] w-[min(900px,calc(100vw-2rem))] overflow-hidden rounded-card border border-border bg-surface p-4">
          <div className="mb-3 flex items-center justify-between gap-3">
            <h2 className="text-sm font-semibold">{selected.name} · 个股资金贡献</h2>
            <button className="text-xs text-muted" onClick={() => setSelected(null)}>关闭</button>
          </div>
          {members.error && <p className="text-sm text-danger">{(members.error as Error).message}</p>}
          <div className="max-h-[70vh] overflow-auto">
            <table className="w-full min-w-[640px] text-left text-xs">
              <thead className="sticky top-0 bg-surface text-muted"><tr><th className="py-1">股票</th><th>价格</th><th>涨跌</th><th>主力净额</th><th>成交额</th><th>缺口</th></tr></thead>
              <tbody>
                {(members.data?.items || []).map(r => (
                  <tr key={r.code} className="border-t border-border">
                    <td className="py-1.5">{r.code} {r.name}</td>
                    <td className="font-mono">{r.price ?? '—'}</td>
                    <td className={cn('font-mono', (r.changePct ?? 0) > 0 ? 'text-bull' : (r.changePct ?? 0) < 0 ? 'text-bear' : '')}>{pct(r.changePct)}</td>
                    <td className="font-mono">{flowMoney(r.netYuan)}</td>
                    <td className="font-mono">{flowMoney(r.amountYuan)}</td>
                    <td className="text-muted">{r.gap || '有效'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-muted">
            <span>共 {members.data?.total ?? 0} 只</span>
            <div className="flex gap-2">
              <button disabled={memberPage <= 1} className="disabled:opacity-40" onClick={() => setMemberPage(p => p - 1)}>上一页</button>
              <span>{memberPage}</span>
              <button disabled={(members.data?.total ?? 0) <= memberPage * 50} className="disabled:opacity-40" onClick={() => setMemberPage(p => p + 1)}>下一页</button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}

function RangePanel() {
  const [start, setStart] = useState(daysAgo(30))
  const [end, setEnd] = useState(today())
  const [period, setPeriod] = useState<'DAY' | 'AM' | 'PM'>('DAY')
  const q = useQuery({
    queryKey: ['sector-flow-range', start, end, period],
    queryFn: ({ signal }) => read<RangeReport>(`${root}/range?startDate=${start}&endDate=${end}&period=${period}`, { signal }),
  })
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <input type="date" value={start} onChange={e => setStart(e.target.value)} className={dateInputClass} />
        <span className="text-muted">至</span>
        <input type="date" value={end} onChange={e => setEnd(e.target.value)} className={dateInputClass} />
        {(['DAY', 'AM', 'PM'] as const).map(p => (
          <button key={p} className={cn('rounded-btn px-2 py-1', period === p ? 'bg-accent/15 text-accent' : 'text-muted')} onClick={() => setPeriod(p)}>{periods[p]}</button>
        ))}
        {[30, 90, 366].map(n => (
          <button key={n} className="rounded-btn border border-border px-2 py-1 text-xs" onClick={() => { setStart(daysAgo(n)); setEnd(today()) }}>近{n}天</button>
        ))}
      </div>
      {q.error && <p className="text-sm text-danger">{(q.error as Error).message}</p>}
      {q.data?.warning && <p className="text-xs text-amber-500">{q.data.warning}</p>}
      <p className="text-xs text-muted">已存交易日快照 {q.data?.savedDays ?? 0} 天</p>
      <div className="overflow-x-auto rounded-card border border-border bg-surface">
        <table className="w-full min-w-[800px] text-left text-xs">
          <thead className="text-muted"><tr><th className="px-3 py-2">行业</th><th>纳入天数</th><th>流入/流出天</th><th>区间净额</th><th>连续片段</th></tr></thead>
          <tbody>
            {(q.data?.sectors || []).slice(0, 80).map(s => (
              <tr key={s.node.key} className="border-t border-border">
                <td className="px-3 py-2">{s.node.name}</td>
                <td>{s.includedDays}</td>
                <td>{s.inflowDays}/{s.outflowDays}</td>
                <td className="font-mono">{flowMoney(s.node.netYuan)}</td>
                <td className="text-muted">{s.sequence?.text || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function IndustryHistoryPanel() {
  const qc = useQueryClient()
  const [code, setCode] = useState('')
  const [qtext, setQtext] = useState('')
  const [start, setStart] = useState(daysAgo(90))
  const [end, setEnd] = useState(today())

  const catalog = useQuery({
    queryKey: ['industry-flow-catalog'],
    queryFn: ({ signal }) => read<Catalog>(`${root}/industry-history/catalog`, { signal }),
    refetchInterval: d => (d.state.data?.job.status === 'RUNNING' ? 3000 : false),
  })
  const report = useQuery({
    queryKey: ['industry-flow-history', code, start, end],
    queryFn: ({ signal }) => read<HistReport>(`${root}/industry-history?code=${encodeURIComponent(code)}&startDate=${start}&endDate=${end}`, { signal }),
    enabled: !!code,
    refetchInterval: d => (d.state.data?.job.status === 'RUNNING' ? 3000 : false),
  })
  const syncCatalog = useMutation({
    mutationFn: () => read(`${root}/industry-history/catalog/sync`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['industry-flow-catalog'] }),
  })
  const syncOne = useMutation({
    mutationFn: () => read(`${root}/industry-history/sync?code=${encodeURIComponent(code)}`, { method: 'POST' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['industry-flow-history'] })
      qc.invalidateQueries({ queryKey: ['industry-flow-catalog'] })
    },
  })

  const filtered = useMemo(() => {
    const t = qtext.trim()
    const items = catalog.data?.items || []
    if (!t) return items.slice(0, 40)
    return items.filter(i => i.code.includes(t.toUpperCase()) || i.name.includes(t)).slice(0, 40)
  }, [catalog.data, qtext])

  useEffect(() => {
    if (!code && catalog.data?.items?.[0]) setCode(catalog.data.items[0].code)
  }, [catalog.data, code])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <button className="rounded-btn border border-border px-2 py-1 hover:text-accent disabled:opacity-50" disabled={syncCatalog.isPending} onClick={() => syncCatalog.mutate()}>
          {syncCatalog.isPending ? '同步中…' : '更新行业列表'}
        </button>
        <span className="text-xs text-muted">目录 {catalog.data?.items.length ?? 0} · 任务 {catalog.data?.job.status ?? 'IDLE'}</span>
        {catalog.data?.job.error && <span className="text-xs text-amber-500">{catalog.data.job.error}</span>}
      </div>
      <div className="grid gap-4 lg:grid-cols-[16rem_1fr]">
        <div className="rounded-card border border-border bg-surface p-3">
          <input value={qtext} onChange={e => setQtext(e.target.value)} placeholder="搜索 BK 码或名称" className="mb-2 w-full rounded-btn border border-border bg-elevated px-2 py-1 text-sm" />
          <ul className="max-h-[480px] space-y-0.5 overflow-y-auto text-sm">
            {filtered.map(i => (
              <li key={i.code}>
                <button className={cn('w-full truncate rounded px-2 py-1 text-left hover:bg-elevated', code === i.code && 'bg-accent/15 text-accent')} onClick={() => setCode(i.code)}>
                  {i.name} <span className="text-muted">{i.code}</span>
                </button>
              </li>
            ))}
            {!filtered.length && <li className="px-2 py-4 text-xs text-muted">暂无目录，请先更新行业列表</li>}
          </ul>
        </div>
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <input type="date" value={start} onChange={e => setStart(e.target.value)} className={dateInputClass} />
            <span className="text-muted">至</span>
            <input type="date" value={end} onChange={e => setEnd(e.target.value)} className={dateInputClass} />
            {[30, 90, 366].map(n => (
              <button key={n} className="rounded-btn border border-border px-2 py-1 text-xs" onClick={() => { setStart(daysAgo(n)); setEnd(today()) }}>近{n}天</button>
            ))}
            <button className="rounded-btn bg-accent px-3 py-1 text-accent-foreground disabled:opacity-50" disabled={!code || syncOne.isPending} onClick={() => syncOne.mutate()}>
              {syncOne.isPending ? '补采中…' : '补采 / 更新所选行业历史'}
            </button>
          </div>
          {(syncCatalog.error || syncOne.error) && <p className="text-sm text-amber-500">{((syncCatalog.error || syncOne.error) as Error).message}</p>}
          {report.data && (
            <>
              <h3 className="text-sm font-semibold">{report.data.name} · 每日主力资金历史</h3>
              <p className="text-xs text-muted">
                本地已存 {report.data.savedRows} 条（{report.data.savedFrom || '—'} ~ {report.data.savedTo || '—'}）。
                区间纳入 {report.data.includedDays} 天，流入 {report.data.inflowDays} / 流出 {report.data.outflowDays}，累计净额 {flowMoney(report.data.netYuan)}。
                任务 {report.data.job.status}{report.data.job.error ? ` · ${report.data.job.error}` : ''}
              </p>
              {report.data.warning && <p className="text-xs text-amber-500">{report.data.warning}</p>}
              <p className="text-xs text-muted">{report.data.sequence?.text}</p>
              <HistoryBars daily={report.data.daily} />
            </>
          )}
          {code && report.isLoading && <p className="text-sm text-muted">读取历史…</p>}
        </div>
      </div>
    </div>
  )
}

export function SectorFlow() {
  const [mode, setMode] = useState<'industry' | 'range' | 'day'>('day')
  const [industryMode, setIndustryMode] = useState<'history' | 'snapshot'>('history')

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader title="资金流向网图" subtitle="行业主力净流入/流出 · 共用库快照与东方财富行业日资金" />
      <div className="min-h-0 flex-1 overflow-y-auto bg-[radial-gradient(circle_at_10%_0%,rgba(32,190,163,0.08),transparent_28%),radial-gradient(circle_at_90%_5%,rgba(240,100,116,0.08),transparent_26%)] px-6 py-5">
        <div className="mx-auto max-w-[1440px] space-y-5">
          <div className="flex flex-wrap gap-1 rounded-btn bg-elevated p-1 w-fit">
            {([['industry', '行业日资金'], ['range', '日期区间'], ['day', '单日']] as const).map(([k, label]) => (
              <button key={k} className={cn('rounded-btn px-3 py-1.5 text-sm', mode === k ? 'bg-surface text-accent shadow-sm' : 'text-muted')} onClick={() => setMode(k)}>{label}</button>
            ))}
          </div>
          {mode === 'industry' && (
            <>
              <div className="flex gap-1 rounded-btn bg-elevated p-1 w-fit text-sm">
                <button className={cn('rounded-btn px-3 py-1', industryMode === 'history' ? 'bg-surface text-accent' : 'text-muted')} onClick={() => setIndustryMode('history')}>行业历史（可补采）</button>
                <button className={cn('rounded-btn px-3 py-1', industryMode === 'snapshot' ? 'bg-surface text-accent' : 'text-muted')} onClick={() => setIndustryMode('snapshot')}>系统已存快照</button>
              </div>
              {industryMode === 'history' ? <IndustryHistoryPanel /> : <RangePanel />}
            </>
          )}
          {mode === 'range' && <RangePanel />}
          {mode === 'day' && <DayPanel />}
        </div>
      </div>
    </div>
  )
}
