export const base = (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");
export const endpoint = (path: string) => base + "/api" + path;
export type Option = {id:string; format:string; height:number|null; size:number|null};
export type Info = {title:string; platform:string; duration:number; thumbnail:boolean; options:Option[]; attribution?:string; license?:string; source_url?:string};
export type Job = {id:string; state:string; info:Info|null; error:string|null; progress:number|null};
export async function request(path:string, signal:AbortSignal, body?:unknown, method=body?"POST":"GET"){
  const res = await fetch(endpoint(path), {method, signal, headers:body?{"Content-Type":"application/json"}:undefined,
    body: body?JSON.stringify(body):undefined, cache:"no-store", credentials:"omit"});
  if (!res.ok) {
    const error = await res.json().catch(()=>({}));
    throw new Error(typeof error.detail === "string"?error.detail:(res.status===429?"rate":"unavailable"));
  }
  if(res.status===204) return;
  if(!res.headers.get("Content-Type")?.includes("application/json")) throw new Error("unavailable");
  return res.json();
}
export function read<T>(key:string,fallback:T):T {try{return JSON.parse(localStorage.getItem("redz-"+key)||"null")??fallback}catch{return fallback}}
export function save(key:string,value:unknown){try{localStorage.setItem("redz-"+key,JSON.stringify(value))}catch{/* Storage may be disabled. */}}
export const sizeText = (n:number) => (n/1e6).toFixed(n>=1e7?0:1)+" MB";
