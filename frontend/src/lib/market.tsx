import { createContext, useContext, type ReactNode } from 'react'

export type Market = 'cn' | 'hk' | 'us'

const MARKET_LABELS: Record<Market, string> = { cn: 'A股', hk: '港股', us: '美股' }

interface MarketCtx {
  market: Market
  setMarket: (m: Market) => void
  label: string
}

const Ctx = createContext<MarketCtx>({ market: 'cn', setMarket: () => {}, label: 'A股' })

export function MarketProvider({ children }: { children: ReactNode }) {
  return (
    <Ctx.Provider value={{ market: 'cn', setMarket: () => {}, label: 'A股' }}>
      {children}
    </Ctx.Provider>
  )
}

export function useMarket(): MarketCtx {
  return useContext(Ctx)
}

export function marketLabel(m: Market): string {
  return MARKET_LABELS[m]
}
