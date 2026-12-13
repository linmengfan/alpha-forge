import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Eye, EyeOff } from 'lucide-react'

/** 注册 / 控制台 / 获取 API Key（不在 UI 展示 API 根地址） */
const DATA_CENTER_HOME = 'https://www.laogoudata.cn/'
const SCOPES = [['full', '全市场'], ['watchlist', '只刷新自选']] as const
const CADENCE = [['off', '关闭自动'], ['1s', '每秒'], ['30s', '每 30 秒'], ['1m', '每分钟'], ['5m', '每 5 分钟'], ['30m', '每 30 分钟'], ['1h', '每小时'], ['close', '每天收盘']] as const
type FetchQuote = {scope: string; cadence: string; points: number; grant: number; yuan: number; pointsPerYuan: number; watchlistCount: number}

export function SettingsDataSourcesPanel() {
  const [scope, setScope] = useState('full')
  const [cadence, setCadence] = useState('1m')
  const [quote, setQuote] = useState<FetchQuote | null>(null)
  const [key, setKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [keyState, setKeyState] = useState<{configured: boolean; masked: string} | null>(null)
  const [keyNotice, setKeyNotice] = useState('')
  const [keyError, setKeyError] = useState('')
  const [savingKey, setSavingKey] = useState(false)
  const [error, setError] = useState('')
  const [running, setRunning] = useState(false)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    fetch('/api/settings/market-fetch').then(async response => {
      const body = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '刷新估算失败')
      setQuote(body)
      setScope(body.scope)
      setCadence(body.cadence)
    }).catch(reason => setError(reason instanceof Error ? reason.message : '刷新估算失败'))
    fetch('/api/settings/quote-key').then(async response => {
      const body = await response.json().catch(() => ({}))
      if (response.ok) setKeyState(body)
    }).catch(() => {})
  }, [])
  function change(nextScope: string, nextCadence: string) {
    setScope(nextScope)
    setCadence(nextCadence)
    setError('')
    fetch('/api/settings/market-fetch', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({scope: nextScope, cadence: nextCadence})})
      .then(async response => {
        const body = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '没有保存')
        setScope(body.scope)
        setCadence(body.cadence)
        setQuote(body)
      }).catch(reason => setError(reason instanceof Error ? reason.message : '没有保存'))
  }
  return <section className="rounded-card border border-border bg-surface p-5 space-y-4">
    <div className="space-y-3">
      <h2 className="text-sm font-semibold">Stock A 股行情服务</h2>
      <p className="text-sm text-secondary">
        沪深京 A 股报价、个股分时和历史行情由内置数据源提供。收盘日线仍优先读取本地库投影。
      </p>
      <Link className="text-sm text-accent" to="/data">查看半小时同步记录</Link>
    </div>
    <div className="space-y-3 border-t border-border pt-4">
      <h2 className="text-sm font-semibold">数据中心 API Key</h2>
      <p className="text-sm text-secondary">
        没有 API Key 时，行情、分时和历史都无法获取。请先到数据中心平台注册并创建 Key；保存前会校验，无效 Key 不会覆盖已有配置。
      </p>
      {keyState?.configured && <p className="text-sm text-secondary">当前已配置 {keyState.masked}。填写新 Key 会替换它。</p>}
      <form className="flex flex-wrap items-center gap-2" onSubmit={event => {
        event.preventDefault()
        setKeyError(''); setKeyNotice('')
        if (key.trim().length < 8) { setKeyError('请填入 API Key'); return }
        setSavingKey(true)
        fetch('/api/settings/quote-key', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({api_key: key.trim()})})
          .then(async response => {
            const body = await response.json().catch(() => ({}))
            if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'API Key 校验失败，未保存')
            setKeyState(body)
            setKey('')
            setShowKey(false)
            setKeyNotice('API Key 已校验并保存，之后的行情请求会带上它。')
          }).catch(reason => setKeyError(reason instanceof Error ? reason.message : 'API Key 校验失败，未保存'))
          .finally(() => setSavingKey(false))
      }}>
        <div className="relative min-w-[16rem] flex-1">
          <input
            className="h-9 w-full rounded-btn border border-border bg-base px-3 pr-9 text-sm text-foreground outline-none focus:border-accent/50"
            type={showKey ? 'text' : 'password'}
            autoComplete="off"
            placeholder="sk-..."
            value={key}
            onChange={event => setKey(event.target.value)}
          />
          <button
            type="button"
            className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-foreground"
            tabIndex={-1}
            aria-label={showKey ? '隐藏密钥' : '显示密钥'}
            onClick={() => setShowKey(value => !value)}
          >
            {showKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
          </button>
        </div>
        <button className="rounded-btn bg-accent px-3 py-1.5 text-sm text-base disabled:opacity-40" type="submit" disabled={savingKey}>{savingKey ? '正在校验…' : '校验并保存'}</button>
      </form>
      <a className="inline-flex text-sm text-accent" href={DATA_CENTER_HOME} target="_blank" rel="noreferrer">打开数据中心平台 · 注册 / 获取 API Key</a>
      {keyNotice && <p className="text-sm text-secondary">{keyNotice}</p>}
      {keyError && <p className="text-sm text-amber-500">{keyError}</p>}
    </div>
    <div className="space-y-3 border-t border-border pt-4">
      <h2 className="text-sm font-semibold">刷新范围和频率</h2>
      <div className="flex flex-wrap gap-2">{SCOPES.map(([value, label]) => <button key={value} aria-pressed={scope === value} className={'rounded-btn border px-3 py-1.5 text-sm ' + (scope === value ? 'border-accent text-accent' : 'border-border text-secondary')} onClick={() => change(value, cadence)}>{label}</button>)}</div>
      <div className="flex flex-wrap gap-2">{CADENCE.map(([value, label]) => <button key={value} aria-pressed={cadence === value} className={'rounded-btn border px-3 py-1.5 text-sm ' + (cadence === value ? 'border-accent text-accent' : 'border-border text-secondary')} onClick={() => change(scope, value)}>{label}</button>)}</div>
      {quote && <p className="text-sm text-secondary">{cadence === 'off' ? '自动更新已关闭，不会定时扣积分。' : <>按当前单价估算，一个交易日约 <b className="text-foreground">{quote.points.toLocaleString()} 积分</b>。每天赠送 {quote.grant} 分后，大约还要 <b className="text-foreground">{quote.yuan} 元</b>（{quote.pointsPerYuan} 积分 = 1 元）。</>}自选按 {quote.watchlistCount} 只、全市场快照 120 分/次、报价每 100 只 5 分估算。</p>}
      <button className="rounded-btn bg-accent px-3 py-1.5 text-sm text-base disabled:opacity-40" disabled={running} onClick={() => {
        setRunning(true); setNotice(''); setError('')
        fetch('/api/settings/market-fetch/run', {method: 'POST'}).then(async response => {
          const body = await response.json().catch(() => ({}))
          if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '没有开始更新')
          setNotice(scope === 'full' ? '已开始更新全市场，完成后可在看板和数据页查看。' : '已开始更新全部自选。')
        }).catch(reason => setError(reason instanceof Error ? reason.message : '没有开始更新')).finally(() => setRunning(false))
      }}>{running ? '正在发起…' : '立即更新所有'}</button>
      {notice && <p className="text-sm text-secondary">{notice}</p>}
      {error && <p className="text-sm text-amber-500">{error}</p>}
    </div>
  </section>
}
