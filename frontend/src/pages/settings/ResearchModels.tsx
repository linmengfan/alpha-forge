import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { BrainCircuit, Zap, Save, Loader2, Check, PlugZap, ArrowUpRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { trendRequest, type ResearchModel, type ResearchModelConfig } from '@/lib/trendApi'

const field = 'w-full rounded-xl border border-border bg-base px-3 py-2.5 text-sm text-foreground outline-none focus:border-accent'

function ModelCard({ entry }: {entry: ResearchModel}) {
  const qc = useQueryClient()
  const [config, setConfig] = useState(entry.config)
  const [key, setKey] = useState(''), [clearKey, setClearKey] = useState(false)
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const Icon = entry.mode === 'deep' ? BrainCircuit : Zap
  const dirty = JSON.stringify(config) !== JSON.stringify(entry.config) || !!key || clearKey
  const edit = <K extends keyof ResearchModelConfig>(name: K, value: ResearchModelConfig[K]) => {
    setConfig(c => ({...c, [name]: value})); setNotice(''); setError('')
  }
  async function save() {
    setBusy('save'); setError(''); setNotice('')
    try {
      const updated = await trendRequest<ResearchModel>(`/models/${entry.mode}`, {config, expected_revision: entry.revision, api_key: key || null, clear_api_key: clearKey}, 'PUT')
      setKey(''); setClearKey(false)
      qc.setQueryData<{items: ResearchModel[]}>(['research-models'], old => ({items: (old?.items ?? []).map(m => m.mode === updated.mode ? updated : m)}))
    } catch(e) {setError((e as Error).message)} finally {setBusy('')}
  }
  async function test() {
    setBusy('test'); setError(''); setNotice('')
    try {
      await trendRequest(`/models/${entry.mode}/test`, {})
      setNotice('连接及工具调用验证通过')
    } catch(e) {setError((e as Error).message)} finally {setBusy('')}
  }
  return <article className="min-w-0 rounded-2xl border border-border bg-surface p-5 xl:p-6 space-y-5">
    <div className="flex items-start gap-3">
      <div className={`p-3 rounded-xl ${entry.mode==='deep'?'bg-violet-500/10 text-violet-400':'bg-accent/10 text-accent'}`}><Icon size={23}/></div>
      <div className="flex-1"><h3 className="text-lg font-semibold">{entry.label}</h3><p className="mt-1 text-xs leading-5 text-secondary">{entry.mode==='deep'?'复杂问题、多维证据核对；预留更多推理空间。':'日常趋势解读与快速核对；控制响应时间与用量。'}</p></div>
    </div>
    <div className="flex flex-wrap items-center gap-2 text-xs"><span className={`rounded-full px-2.5 py-1 ${entry.configured?'bg-accent/10 text-accent':'bg-warning/10 text-warning'}`}>{entry.configured?'已配置 · 可测试':'待配置'}</span><span className="text-muted">{entry.inherited?'初始配置来自通用模型':`独立配置 · 版本 ${entry.revision}`}</span></div>
    <div className="space-y-4">
      <label className="block text-xs text-secondary">API 地址<input aria-label={`${entry.label} API 地址`} className={field+' mt-2'} value={config.base_url} onChange={e=>edit('base_url',e.target.value)} placeholder="https://api.deepseek.com/v1"/></label>
      <label className="block text-xs text-secondary">模型名称<input aria-label={`${entry.label}模型名称`} className={field+' mt-2'} value={config.model} onChange={e=>edit('model',e.target.value)} placeholder="填写服务提供方的模型 ID"/></label>
      <div className="grid sm:grid-cols-2 gap-3">
        <label className="text-xs text-secondary">接口协议<select className={field+' mt-2'} value={config.protocol} onChange={e=>setConfig(c=>({...c,protocol:e.target.value as ResearchModelConfig['protocol'],thinking:'default',reasoning_effort:'default'}))}><option value="compatible">OpenAI 兼容</option><option value="deepseek">DeepSeek</option></select></label>
        <label className="text-xs text-secondary">思考模式<select className={field+' mt-2'} value={config.thinking} disabled={config.protocol!=='deepseek'} onChange={e=>edit('thinking',e.target.value as ResearchModelConfig['thinking'])}><option value="default">由模型决定</option><option value="disabled">普通 · 关闭深度思考</option><option value="enabled">深度 · 开启思考</option></select></label>
      </div>
      <label className="block text-xs text-secondary">密钥来源<select aria-label={`${entry.label}密钥来源`} className={field+' mt-2'} value={config.key_source} onChange={e=>edit('key_source',e.target.value as ResearchModelConfig['key_source'])}><option value="shared">复用通用模型密钥（仅同一服务）</option><option value="independent">使用独立密钥</option></select></label>
      {config.key_source==='independent'&&<div><input aria-label={`${entry.label} API Key`} type="password" autoComplete="new-password" className={field} value={key} onChange={e=>setKey(e.target.value)} placeholder={entry.has_independent_key?'已保存密钥，留空保持不变':'填写该服务的 API Key'}/>{entry.has_independent_key&&<label className="flex gap-2 mt-2 text-xs text-secondary"><input type="checkbox" checked={clearKey} onChange={e=>setClearKey(e.target.checked)}/>清除已保存的独立密钥</label>}</div>}
      <details className="rounded-xl border border-border p-3 text-xs text-secondary"><summary className="cursor-pointer">推理强度与用量上限</summary><div className="grid sm:grid-cols-2 gap-3 pt-4">
        <label className="sm:col-span-2">推理强度<select className={field+' mt-2'} disabled={config.thinking==='disabled'} value={config.reasoning_effort} onChange={e=>edit('reasoning_effort',e.target.value as ResearchModelConfig['reasoning_effort'])}><option value="default">模型默认</option><option value="low">低 · low</option>{config.protocol!=='deepseek'&&<option value="medium">中 · medium</option>}<option value="high">高 · high</option><option value="max">最高 · max（需模型支持）</option></select></label>
        <label>单轮输出上限<input type="number" min={512} max={32768} className={field+' mt-2'} value={config.max_output_tokens} onChange={e=>edit('max_output_tokens',Number(e.target.value))}/></label>
        <label>上下文窗口<input type="number" min={4096} max={2000000} className={field+' mt-2'} value={config.context_window} onChange={e=>edit('context_window',Number(e.target.value))}/></label>
        <p className="sm:col-span-2 text-muted leading-5">按模型实际支持填写。输出上限包含提供方计入的思考 Token，深度研究可能使用更多额度。</p>
      </div></details>
    </div>
    {entry.issue&&<p className="text-xs text-warning">{entry.issue}</p>}
    {error&&<p role="alert" className="text-sm text-danger break-words">{error}</p>}
    {notice&&<p role="status" className="text-xs text-accent flex gap-2"><Check size={15}/>{notice}</p>}
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
      <button disabled={!!busy||dirty||!entry.configured} onClick={test} className="flex items-center gap-2 text-xs text-secondary hover:text-foreground disabled:opacity-40">{busy==='test'?<Loader2 size={15} className="animate-spin"/>:<PlugZap size={15}/>}测试已保存配置</button>
      <button disabled={!!busy} onClick={save} className="rounded-xl bg-accent px-4 py-2.5 text-sm text-white flex items-center gap-2 disabled:opacity-40">{busy==='save'?<Loader2 size={15} className="animate-spin"/>:<Save size={15}/>}保存{entry.label}</button>
    </div>
  </article>
}

export function ResearchModels() {
  const data=useQuery({queryKey:['research-models'],queryFn:()=>trendRequest<{items:ResearchModel[]}>('/models')})
  return <section className="space-y-5 pb-5 border-b border-border">
    <header className="flex flex-wrap justify-between items-start gap-3"><div><h2 className="text-2xl font-semibold tracking-tight">研究模型</h2><p className="text-sm text-secondary mt-2 leading-6">普通推理与深度研究分别配置，在智能问答中按需选择。</p></div><Link to="/trend-chat" className="inline-flex gap-1 items-center text-xs text-accent py-2">前往智能问答<ArrowUpRight size={15}/></Link></header>
    {data.isLoading&&<p className="text-sm text-muted">正在读取模型配置…</p>}
    {data.error&&<p role="alert" className="text-danger text-sm">{data.error.message}</p>}
    <div className="grid xl:grid-cols-2 gap-5">{data.data?.items.map(entry=><ModelCard key={`${entry.mode}:${entry.revision}:${JSON.stringify(entry.config)}`} entry={entry}/>)}</div>
    <p className="text-xs text-muted leading-6">保存配置不调用模型；点击测试会发起一次小型工具调用。研究会记录当次模型和配置版本，修改配置不会使旧任务自动切换模型。</p>
  </section>
}
