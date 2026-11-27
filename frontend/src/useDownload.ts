import {useEffect,useRef,useState} from "react";
import {endpoint,request,type Job,type Info,type Option} from "./api";

export function useDownload(record:(info:Info,format:string,url:string)=>void){
  const [job,setJob]=useState<Job|null>(null), [phase,setPhase]=useState("idle"), [error,setError]=useState("");
  const [progress,setProgress]=useState<number|null>(null), [elapsed,setElapsed]=useState(0);
  const [file,setFile]=useState<{url:string;name:string}|null>(null);
  const active=useRef<AbortController|null>(null), id=useRef(""), source=useRef(""), blob=useRef("");
  function reset(){
    active.current?.abort();
    if(id.current) void request("/jobs/"+id.current,AbortSignal.timeout(5000),undefined,"DELETE").catch(()=>{});
    id.current="";
    if(blob.current) URL.revokeObjectURL(blob.current);
    blob.current="";setJob(null);setFile(null);setPhase("idle");setError("");setProgress(null);setElapsed(0);
  }
  useEffect(()=>()=>{active.current?.abort();if(blob.current)URL.revokeObjectURL(blob.current)},[]);
  const busy=["connecting","queued","analyzing","preparing","receiving"].includes(phase);
  useEffect(()=>{
    if(!busy)return;
    const start=Date.now();setElapsed(0);
    const timer=setInterval(()=>setElapsed(Math.floor((Date.now()-start)/1000)),1000);
    return ()=>clearInterval(timer);
  },[busy]);
  const fail=(e:unknown,c:AbortController)=>{
    if(active.current!==c||c.signal.aborted)return;
    const reason=e instanceof Error?e.message:"unavailable";
    setError(navigator.onLine?reason:"offline");setPhase("error");
  };
  async function watch(current:Job,c:AbortController){
    const deadline=Date.now()+12*60000;
    while(!c.signal.aborted){
      setJob(current);setPhase(current.state);setProgress(current.progress);
      if(current.state==="error")throw new Error(current.error||"source");
      if(["ready","options"].includes(current.state))return current;
      if(Date.now()>deadline)throw new Error("timeout");
      await new Promise(resolve=>setTimeout(resolve,1300));
      current=await request("/jobs/"+current.id,AbortSignal.any([c.signal,AbortSignal.timeout(90000)]));
    }
    throw new DOMException("Aborted","AbortError");
  }
  async function analyze(url:string){
    reset();
    if(!navigator.onLine){setPhase("error");setError("offline");return}
    const c=new AbortController();active.current=c;source.current=url;setPhase("connecting");
    try{
      const j:Job=await request("/jobs",AbortSignal.any([c.signal,AbortSignal.timeout(100000)]),{url});
      if(c.signal.aborted)return;
      id.current=j.id;await watch(j,c);
    }catch(e){fail(e,c)}
  }
  async function prepare(option:Option){
    if(!job?.info || !active.current)return;
    const c=active.current;
    setPhase("preparing");setProgress(null);
    try{
      const state=await request("/jobs/"+job.id+"/prepare",AbortSignal.any([c.signal,AbortSignal.timeout(90000)]),{option:option.id});
      const ready=await watch(state,c);
      setPhase("receiving");setProgress(null);
      const res=await fetch(endpoint("/jobs/"+ready.id+"/file"),{signal:AbortSignal.any([c.signal,AbortSignal.timeout(600000)]),credentials:"omit"});
      if(!res.ok)throw new Error((await res.json().catch(()=>({}))).detail||"unavailable");
      const total=Number(res.headers.get("Content-Length")||0);
      if(!res.body)throw new Error("unavailable");
      const reader=res.body.getReader();const chunks:ArrayBuffer[]=[];let bytes=0;
      while(true){
        const {value,done}=await reader.read();if(done)break;
        bytes+=value.byteLength;
        if(bytes>100_000_000)throw new Error("limit");
        chunks.push(value.slice().buffer);
        if(total)setProgress(Math.floor(bytes*100/total));
      }
      if(!bytes||(total&&bytes!==total))throw new Error("unavailable");
      const url=URL.createObjectURL(new Blob(chunks,{type:res.headers.get("Content-Type")||"application/octet-stream"}));
      blob.current=url;
      const ext=option.format.toLowerCase();
      const name=(job.info.title.replace(/[^\p{L}\p{N} _-]/gu,"").slice(0,75)||"RedzSave")+"."+ext;
      setFile({url,name});setPhase("done");
      const a=document.createElement("a");a.href=url;a.download=name;document.body.appendChild(a);a.click();a.remove();
      record(job.info,ext,source.current);
    }catch(e){fail(e,c)}
  }
  return {job,phase,busy,progress,elapsed,error,file,reset,analyze,prepare};
}
