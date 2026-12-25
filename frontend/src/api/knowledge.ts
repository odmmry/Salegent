import { RequestError } from '../utils/request'

export interface Guide {
  product: string; release: string; topic: string; platform: string; title: string
  url: string; reviewed: string; expires: string; body: string
}
export interface Job extends Omit<Guide,'body'> {
  id: number; status: string; base: number; revision: number; active: number | null
  kind?: ServiceKind; key?: string
  expired: boolean; author: number; created: number; built: number; count: number; error: string | null
}
export interface Overview {
  service_types: Record<ServiceKind,string>; service_topics: Record<string,string>; intake_model: boolean
  jobs: Job[]; revisions: Record<string, number>; sources: Record<string, string>; topics: Record<string, string>
  events: {job: number; action: string; actor: number; created: number; revision: number}[]
}
export type Part = {heading: string; body: string; page?: number | null; parent?:string}

export async function guides<T>(token: string, path = '', body?: object): Promise<T> {
  const result = await fetch('/api/admin/knowledge'+path, {
    method: body ? 'POST' : 'GET', cache: 'no-store',
    headers: {'X-Staff-Session':token, 'Content-Type':'application/json'},
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await result.json()
  if (!result.ok) throw new RequestError(result.status,
    typeof data.detail === 'string' ? data.detail : '请检查资料字段和长度')
  return data
}

export type ServiceKind = 'faq' | 'case' | 'policy' | 'table' | 'article'
export interface ServiceDoc {
  kind: ServiceKind; key: string; topic: string; title: string; body: string
  reviewed: string; expires: string
}
export type ServiceHit = Pick<ServiceDoc,'kind'|'title'|'topic'|'reviewed'> & {
  id: string; heading: string; text: string
}
