const fs=require('fs'),vm=require('vm'),path=require('path'),assert=require('assert'),{N,all}=require('./dom_fixture.cjs'),root=path.resolve(process.argv[2]);
N.prototype.querySelector=function(s){return all(this).slice(1).find(n=>s.startsWith('#')?n.id===s.slice(1):s.startsWith('.')?(n.className||'').split(' ').includes(s.slice(1)):n.tag===s)||null;};
N.prototype.querySelectorAll=function(s){return all(this).slice(1).filter(n=>s.split(',').includes(n.tag));};
N.prototype.cloneNode=function(){return el(this.tag,{...this.attrs,id:this.id},...this.children.map(x=>typeof x==='object'?x.cloneNode(true):x));};
const el=(...args)=>{const n=new N(...args);n.style={};n.dataset={};n.isConnected=true;return n;},queue=[],calls=[];
const c={console,Date,Intl,BigInt,Map,Set,Number,Object,JSON,Promise,queueMicrotask:f=>queue.push(f),setTimeout:()=>1,clearTimeout:()=>{},requestAnimationFrame:()=>{},document:{addEventListener:()=>{},getElementById:()=>null,createElementNS:(_,tag)=>el(tag)}};c.window=c;vm.createContext(c);
for(const file of ['vault_estimator','inline_vault','builder_values','builder'])vm.runInContext(fs.readFileSync(path.join(root,file+'.js'),'utf8'),c);
const api=async url=>{calls.push(url);return {json:async()=>url==='/api/builder/vault-state'?{workspace:null}:{wallets:[{id:'wallet',kind:'descriptor',name:'Saved wallet',owner:'Owner',btc:'1',aud:'100000',can_send:true,can_receive:true}],price:'100000'}};};
(async()=>{for(const saved of [false,true]){
 const draft={nodes:[{id:'network-fee',x:400,y:330},...(saved?[{id:'wallet',x:30,y:20}]:[])],edges:[],...(saved?{template:{id:'saved',name:'Saved template',revision:1}}:{})};
 const page=c.WallabyBuilder.restoreView({scope:saved?'saved':'new',el,api,button:(text,cls,onclick)=>el('button',{class:cls,onclick},text),icon:name=>el('svg',{},name),btc:String,cash:String,toast:message=>{throw Error(message)},workspace:{workspace:{id:'work',draft,operations:[]},save:async()=>{}}});
 while(queue.length)await queue.shift()();await new Promise(r=>setImmediate(r));
 const text=all(page).flatMap(n=>n.children.filter(x=>typeof x==='string')).join(' ');
 assert(!text.includes('undefined'),text);assert(!all(page).some(n=>n.className==='error-banner'),text);
 assert(page.querySelector('#builder-plan'),'diagram renders for '+(saved?'saved template':'new transaction'));
 assert(page.querySelector('.transaction-policy-progress'),'real vault progress component mounts');
 if(saved)assert(text.includes('Saved template'));
 }
 assert.equal(calls.filter(x=>x==='/api/builder/vault-state').length,2);
 console.log('PASS: new and saved transaction diagrams render with the actual inline vault component and check policy status.');
})().catch(e=>{console.error(e);process.exit(1)});
