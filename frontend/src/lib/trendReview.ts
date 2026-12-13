export interface ReviewMetrics {
  score_count?:number;mean_score?:number|null
  total:number;reviewed:number;waiting:number;unavailable:number;expected_count:number;mean_expected_pct:number|null
  prospective:number;excluded:number;paired:number;paired_expected_pct:number|null;mean_actual_pct:number|null;mae_pp:number|null
  eligible:number;matched:number;direction_match_rate:number|null;up:number;down:number;flat:number;positive_rate:number|null;review_rate:number|null;target_days:number
}
export interface ReviewStock {job_id:string;symbol:string;name:string;as_of:string;target_date:string|null;direction:string;score?:number|null;score_version?:string|null;expected_pct:number|null;scenario_pct?:number[];actual_pct:number|null;error_pp:number|null;state:string;eligible:boolean;direction_match?:boolean;prospective:boolean;note:string}
export interface ReviewStrategy {id:string;label:string;version:string|null;digest?:string;definition?:Record<string,string>;provenance?:string;sort?:string;exclude?:string;combination?:string}
export interface ReviewSkill {symbol:string;name:string;version:number;digest:string}
export interface ReviewOverview {metrics:ReviewMetrics;jobs:number;completed:number;completion_rate:number|null;latest_batch?:{id:string;status:string;created_at:string;metrics:ReviewMetrics}|null;latest:ReviewStock[];strategies:(ReviewStrategy&{metrics:ReviewMetrics;jobs:number})[];skills:{name:string;version:number;digest:string;metrics:ReviewMetrics;jobs:number}[];policy:string}
export const pct=(value:number|null|undefined,signed=true)=>value==null?'—':`${signed&&value>0?'+':''}${value.toFixed(2)}%`
export const moveColor=(value:number|null|undefined)=>value==null?'text-muted':value>0?'text-bull':value<0?'text-bear':'text-secondary'
export const formatScore=(value:number|null|undefined,digits=0)=>value==null||!Number.isFinite(value)||value<0||value>100?'未评分':`${value.toFixed(digits)} / 100`
export const scoreColor=(value:number|null|undefined)=>value==null||!Number.isFinite(value)||value<0||value>100?'text-muted':value>=60?'text-bull':value<=40?'text-bear':'text-secondary'
export const reviewLabels:Record<string,string>={PENDING:'待收盘',WAITING_DATA:'待行情',REVIEWED:'已核对',UNAVAILABLE:'无法核对',BASIS_MISMATCH:'口径待核验'}
