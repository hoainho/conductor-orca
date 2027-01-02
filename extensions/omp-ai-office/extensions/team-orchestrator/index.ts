import {Controller} from "./controller.ts"
import {rehearsal} from "./conductor-rehearsal.ts"

// An explicitly loaded, opt-in OMP rehearsal extension. No live provider,
// policy/config write, profile read, repository mutation or worker launch.
export default function team(pi:any){
 const report=(controller:Controller)=>{
   const {prReady,...facts}=controller.report()
   return {...facts,mode:"rehearsal",liveDispatch:false,artifactReady:prReady,repositoryPrReady:false}
 }
 const active=new Map<string,Controller>()
 const last=new Map<string,Controller>()
 pi.on("session_shutdown",(_:unknown,ctx:any)=>{
   const key=ctx.sessionManager.getSessionId()
   active.get(key)?.cancel()
   last.delete(key)
 })
 for(const cmd of ["doctor","status","report","explain","run","cancel"]){
   pi.registerCommand("team-"+cmd,{description:"Conductor AI Office rehearsal • "+cmd,handler:async(args:string,ctx:any)=>{
     const key=ctx.sessionManager.getSessionId()
     const say=(value:unknown)=>ctx.ui.notify(JSON.stringify(value),"info")
     try{
       if(typeof key!=="string" || !key)throw Error("invalid session")
       const current=active.get(key)
       const shown=current??last.get(key)
       if(cmd==="doctor") {
         const info=await ctx.getContextBreakdown?.()
         return say({version:"conductor-rehearsal/1",mode:"rehearsal",liveDispatch:false,
           entitlement:"unknown",usedTokens:info?.usedTokens,thresholdTokens:info?.thresholdTokens})
       }
       if(cmd==="cancel")current?.cancel()
       if(cmd!=="run")return say(cmd==="explain"?
         {mode:"rehearsal",liveDispatch:false,repositoryPrReady:false,events:shown?.state.events??[]}:
         shown?report(shown):"idle")
       if(args.trim()!=="--rehearsal" || current)return say({status:"blocked",blocker:"explicit offline rehearsal required",liveDispatch:false})
       const controller=rehearsal()
       active.set(key,controller)
       last.set(key,controller)
       try{await controller.runBounded();say(report(controller))}
       finally{active.delete(key)}
     }catch{return say({status:"blocked",blocker:"rehearsal prerequisites or policy failed",liveDispatch:false})}
   }})
 }
}
