import { createHash } from "node:crypto"
import { assert, resolve, roles, Slots, type Binding, type Candidate, type Task } from "./policy.ts"
import {ActionCatalog, accept, plan, payload, decompose, type TaskContract,type Receipt,type Dispatch,type ResultContract} from "./contracts.ts"
export const hash=(x:unknown)=>createHash("sha256").update(JSON.stringify(x)).digest("hex")
export type Usage={tokens?:number,cost?:number,upstreamModel?:string,serviceTier?:string,premiumRequests?:number}
export type Check={name:string,exit:number,log:string}
export type Decision={objective:string,criteria:string[],stateRevision:number,candidates:Candidate[],evidence:string[],
  remaining:number,policy:string,rubric:string,project:string,base:string,capabilities:string}
export type Ports={
  binding:(c:Candidate)=>Binding, authorize:(task:Task,c:Candidate|"jev"|"verify")=>boolean,
  judge:(d:Decision,s:AbortSignal)=>Promise<{choice:string,usage:Usage}>,
  worker:(c:Candidate,t:Task,artifact:string,s:AbortSignal,dispatch?:Dispatch)=>Promise<{text:string,usage:Usage,receipt?:Receipt}>,
  verify:(task:Task,artifact:string,s:AbortSignal)=>Promise<Check[]>,
  persist:(snapshot:State)=>void, version:string
}
export type State={
  status:string,taskHash:string,rev:number,attempt:number,artifact:string,digest:string,tests:Check[],
  reviewed:string,approved:string,events:Record<string,unknown>[],spent:number,started:number,
  completed:string[],verified:string,findings:string[],blocker:string,producer?:Candidate,acceptedAt?:number
}
export class RetryableJudgment extends Error {}
export class Controller {
  task:TaskContract; p:Ports; state:State; slots:Slots; timeout:number
  #flight?:Promise<State>; #boundedFlight?:Promise<State>; #stop=new AbortController(); #cache=new Map<string,string>()
  constructor(task:TaskContract,p:Ports,slots=new Slots(),timeout=60000,prior?:State){
    this.task=decompose(task);task=this.task;this.p=p;this.slots=slots;this.timeout=timeout
    assert([task.id,task.base,task.project,task.owner,task.objective,task.scope].every(x=>typeof x==="string"&&x.trim()))
    assert(task.criteria.length && task.checks.length && task.candidates.length &&
      task.candidates.every(c=>ActionCatalog.assign.roles.some(r=>r===c.role)) && Number.isSafeInteger(task.budget)&&task.budget>0)
    plan(this.task)
    const taskHash=hash(task)
    assert(!prior||prior.taskHash===taskHash,"contract changed")
    this.state=prior?structuredClone(prior):{status:"received",taskHash,rev:0,attempt:0,artifact:"",digest:"",
      completed:[],verified:"",findings:[],tests:[],reviewed:"",approved:"",events:[],spent:0,started:Date.now(),blocker:""}
    if(prior) {
      assert(Array.isArray(prior.completed) && prior.completed.every(id=>typeof id==="string"&&id.length>0) &&
        prior.completed.length===new Set(prior.completed).size && Number.isSafeInteger(prior.spent) &&
        prior.spent>=0 && prior.spent<=task.budget,"checkpoint")
      if(prior.digest) {assert(hash([task.base,prior.artifact])===prior.digest,"checkpoint");if(task.slices)payload(prior.artifact,task.files)}
      if(["pending_approval","accepted"].includes(prior.status))assert(prior.digest && this.ready(),"checkpoint")
    }
    if(prior&&["running","verifying","reviewing","ready"].includes(prior.status)){
      for(const event of this.state.events)if(event.reservation==="held")event.reservation="unknown"
      this.mark("blocked","interrupted: reconcile")
    }
  }
  private mark(status:string,blocker=""){
    const st=this.state;st.status=status;st.blocker=blocker;st.rev++
    this.p.persist(structuredClone(st))
  }
  private check(rev:number){
    assert(!this.#stop.signal.aborted && this.state.rev===rev && hash(this.task)===this.state.taskHash,"stale")
  }
  private async call<T extends {usage:Usage}>(c:Candidate|"jev"|"verify",invoke:(s:AbortSignal)=>Promise<T>,target:Task=this.task){
    const st=this.state,rev=st.rev,t=this.task
    // Authorize both the owning contract and the precise slice. Persisting the
    // dispatch can yield to a policy change; root access alone never permits a
    // revoked slice to reach the provider.
    const allowed=()=>this.p.authorize(t,c)&&(target===t||this.p.authorize(target,c))
    this.check(rev)
    assert(allowed(),"permission")
    const details=typeof c==="string"?{}:resolve(c,this.p.binding(c))
    const release=c==="verify"?()=>{}:this.slots.take(c==="jev"?c:c.role,c!=="jev"&&roles[c.role][0]!=="codex")
    const timer=new AbortController(), signal=AbortSignal.any([timer.signal,this.#stop.signal])
    const alarm=setTimeout(()=>timer.abort(),this.timeout)
    const event:Record<string,unknown>={purpose:typeof c==="string"?c:c.role,...details,attempt:st.attempt,rev,reservation:"held"}
    let started=false
    try{
      if(c!=="verify"){assert(st.spent<t.budget,"budget");st.spent++}
      st.events.push(event);this.p.persist(structuredClone(st))
      const start=Date.now()
      this.check(rev);assert(allowed(),"permission")
      // Receipt accounting is independent of accepting the candidate. Preserve usage
      // even if timeout/cancellation wins before a transport response arrives.
      started=true
      let pending:Promise<T>
      try{pending=Promise.resolve(invoke(signal))}catch(e){pending=Promise.reject(e)}
      const result=pending.then(value=>{
        event.ms=Date.now()-start;event.usage=value.usage;event.reservation="settled"
        if(this.#stop.signal.aborted || this.state.rev!==rev)event.late=true
        this.p.persist(structuredClone(st))
        return value
      }).finally(release)
      const value=await Promise.race([result,new Promise<never>((_,reject)=>{
        const abort=()=>reject(Error("timeout/cancel"))
        if(signal.aborted) abort();else signal.addEventListener("abort",abort,{once:true})
      })])
      this.check(rev)
      assert(allowed(),"permission")
      return value
    }catch(e){
      if(!started && c!=="verify" && st.events.includes(event))st.spent--
      if(event.reservation!=="settled")event.reservation=started?"unknown":"not_dispatched"
      // cancel() may already have committed the terminal status. Its snapshot must
      // not retain a reservation that is no longer being awaited.
      if(this.#stop.signal.aborted && st.events.includes(event))this.p.persist(structuredClone(st))
      throw e
    }finally{clearTimeout(alarm);if(!started)release()}
  }
  private async dispatch(c:Candidate,t:Task,artifact:string,action:Dispatch["action"]){
    const st=this.state
    const d:Dispatch={id:hash([st.taskHash,st.attempt,t.id,st.rev,action]),task:this.task.id,
      slice:t.id,attempt:st.attempt,revision:st.rev,action,digest:action==="review"?st.digest:hash([this.task.base,artifact]),
      evidence:[...st.tests.map(hash),...st.findings.map(hash)]}
    assert(ActionCatalog[action].roles.some(role=>role===c.role) && this.p.authorize(t,c),"permission")
    st.events.push({dispatch:structuredClone(d)})
    const result=await this.call(c,s=>this.p.worker(c,structuredClone(t),artifact,s,structuredClone(d)),t)
    this.check(d.revision)
    assert(this.p.authorize(t,c),"permission")
    accept(d,result.receipt,st.completed)
    if(result.receipt)Object.assign(st.events.at(-1)!,{jobId:result.receipt.jobId,agentId:result.receipt.agentId})
    assert(typeof result.text==="string" && result.text.length && Buffer.byteLength(result.text)<64000,"artifact")
    return result.text
  }
  async choose(){
    const t=this.task,st=this.state
    const candidates=t.candidates.filter(c=>{
      try{resolve(c,this.p.binding(c));return this.p.authorize(t,c)}catch{return false}
    })
    assert(candidates.length,"capability")
    const d:Decision={project:t.project,base:t.base,objective:t.objective,criteria:t.criteria,stateRevision:st.rev,
      candidates,evidence:[st.digest,...st.tests.map(hash)],policy:"v4",rubric:"assign/1",remaining:t.budget-st.spent,
      capabilities:hash([this.p.version,candidates.map(c=>this.p.binding(c))])}
    const key=hash(d)
    let choice=this.#cache.get(key),source=choice?"cache":"rule"
    if(!choice&&candidates.length===1)choice="c0"
    if(!choice){
      source="jev"
      for(let i=0;i<2;i++){
        try{choice=(await this.call("jev",s=>this.p.judge(d,s))).choice;break}
        catch(e){if(i||!(e instanceof RetryableJudgment))throw e}
      }
    }
    this.check(d.stateRevision)
    const selected=candidates.find((_,i)=>choice==="c"+i)
    st.events.push({source,choice:selected?choice:"abstain",candidates,evidence:d.evidence,key,reason:"assignment"})
    assert(selected,"triage")
    this.#cache.set(key,choice!)
    return selected
  }
  run(){
    if(this.#flight)return this.#flight
    this.#flight=this.execute().finally(()=>{this.#flight=undefined})
    return this.#flight
  }
  runBounded(){
    if(this.#boundedFlight)return this.#boundedFlight
    this.#boundedFlight=this.executeBounded().finally(()=>{this.#boundedFlight=undefined})
    return this.#boundedFlight
  }
  private async executeBounded(){
    let result=await this.run()
    while(result.status==="failed" && result.attempt<2 && result.findings.length && result.spent<this.task.budget){
      this.repair()
      result=await this.run()
    }
    return result
  }
  private async execute(){
    const st=this.state,t=this.task
    if(!["received","recheck","repair"].includes(st.status))return st
    try{
      if(st.status!=="recheck"){
        assert(st.attempt<2,"attempt limit")
        this.mark("ready")
        const rev=st.rev,c=st.producer??await this.choose()
        this.check(rev)
        st.producer=c;st.attempt++;this.mark("running")
        const integrated:Record<string,string>=Object.create(null)
        const action=st.attempt===1?"assign":"repair"
        for (const slice of t.slices?plan(t):[t]){
          const context=t.slices?JSON.stringify({previous:st.artifact,findings:st.findings,integrated}):st.artifact
          const text=await this.dispatch(c,slice,context,action)
          if(t.slices)Object.assign(integrated,payload(text,slice.files))
          else this.replace(text)
        }
        if(t.slices)this.replace(JSON.stringify(integrated))
        this.mark("recheck")
      }
      this.mark("verifying")
      const r=st.rev
      const {checks}=await this.call("verify",async s=>({usage:{},checks:await this.p.verify(t,st.artifact,s)}))
      this.check(r);st.tests=structuredClone(checks)
      if(!t.checks.every(name=>checks.some(x=>x.name===name))||checks.some(x=>x.exit!==0)){
        st.findings=checks.filter(x=>x.exit!==0).map(x=>"failed: "+x.name);this.mark("failed","verification");return st
      }
      st.verified=hash([st.digest,st.tests]);this.mark("reviewing")
      const reviewer:Candidate=t.risks.length?{role:"audit",effort:"high"}:{role:"review",effort:"medium"}
      assert(st.producer && this.p.binding(st.producer).provider!==this.p.binding(reviewer).provider,"independence")
      const reply=await this.dispatch(reviewer,t,st.artifact,"review")
      this.check(r+1)
      assert(hash([t.base,st.artifact])===st.digest && st.verified===hash([st.digest,st.tests]),"stale")
      if(reply!=="PASS "+st.digest){
        assert(reply.startsWith("FAIL "+st.digest+" "),"findings")
        st.findings=[reply.slice(("FAIL "+st.digest+" ").length).slice(0,1000)]
        this.mark("failed","findings")
        return st
      }
      st.reviewed=st.digest;this.mark("pending_approval")
    }catch(e){
      if(!this.#stop.signal.aborted){
        const msg=e instanceof Error?e.message:""
        this.mark("blocked",["capability","permission","busy","budget","verification","timeout/cancel","findings","triage","effort","stale"].includes(msg)?msg:"unverified")
      }
    }
    return st
  }
  private replace(text:string){
    if(this.task.slices)payload(text,this.task.files)
    Object.assign(this.state,{verified:"",findings:[],artifact:text,digest:hash([this.task.base,text]),tests:[],reviewed:"",approved:"",acceptedAt:undefined})
  }
  patch(text:string){
    assert(!this.#flight && ["accepted","failed","pending_approval","recheck"].includes(this.state.status) && this.state.digest && text.length>0 && text.length<64000)
    this.replace(text);this.mark("recheck")
  }
  repair(){
    assert(!this.#flight&&this.state.status==="failed"&&this.state.attempt<2)
    this.mark("repair")
  }
  cancel(){
    if(["accepted","cancelled"].includes(this.state.status))return
    this.#stop.abort();this.mark("cancelled")
  }
  ready(){
    const st=this.state
    return ["pending_approval","accepted"].includes(st.status) && !!st.digest &&
      hash(this.task)===st.taskHash && hash([this.task.base,st.artifact])===st.digest &&
      st.reviewed===st.digest && st.verified===hash([st.digest,st.tests]) &&
      (st.status==="accepted"?st.approved===st.digest && Number.isFinite(st.acceptedAt):!st.approved && st.acceptedAt===undefined) &&
      this.task.checks.every(n=>st.tests.some(c=>c.name===n)) && st.tests.every(c=>c.exit===0)
  }
  exportVerified(digest:string){
    assert(this.ready() && digest===this.state.digest && this.p.authorize(this.task,"verify"),"permission")
    return this.task.slices?payload(this.state.artifact,this.task.files):{[this.task.files[0]]:this.state.artifact}
  }
  approve(owner:string,digest:string){
    const st=this.state
    assert(this.p.authorize(this.task,"verify")&&this.ready()&&st.status==="pending_approval"&&owner===this.task.owner&&digest===st.reviewed&&digest===hash([this.task.base,st.artifact]))
    st.approved=digest;st.acceptedAt=Date.now();this.mark("accepted")
  }
  report():ResultContract & {timeToAccept:number|null,rework:number,escapedDefects:null,prReady:boolean}{
    const {artifact,...facts}=structuredClone(this.state)
    const calls=facts.events.filter(e=>e.purpose && e.purpose!=="verify")
    const stCount=(events:typeof calls,status:string)=>events.filter(e=>e.reservation===status).length
    const observed=calls.map(e=>e.usage as Usage|undefined)
    const total=(key:"tokens"|"cost")=>observed.every(u=>Number.isFinite(u?.[key]))?
      observed.reduce((n,u)=>n+u![key]!,0):null
    return {...facts,accounting:{reserved:stCount(calls,"held"),unknown:stCount(calls,"unknown"),settled:stCount(calls,"settled"),
      tokens:total("tokens"),cost:total("cost")},files:[...this.task.files],prReady:this.ready(),quota:"unknown",timeToAccept:facts.acceptedAt?facts.acceptedAt-facts.started:null,
      rework:Math.max(0,facts.attempt-1),escapedDefects:null,handoffBytes:Buffer.byteLength(artifact)}
  }
}
