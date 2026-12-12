const fs=require('fs'),vm=require('vm'),path=require('path'),assert=require('assert'),{N,all}=require('./dom_fixture.cjs'),root=path.resolve(process.argv[2]);
const el=(...args)=>{const n=new N(...args);n.style={};n.dataset={};n.getBoundingClientRect=()=>({left:0,top:0});return n;};N.prototype.getAttribute=function(k){return this.attrs[k]};
const c={window:{},document:{createElementNS:(_,tag)=>el(tag)}};vm.createContext(c);for(const name of ['builder_values','salary_diagram'])vm.runInContext(fs.readFileSync(root+'/'+name+'.js','utf8'),c);
const G=c.window.WallabyBuilderValues,ev=(target,extras={})=>({target,button:0,clientX:0,clientY:0,stopPropagation(){},preventDefault(){},...extras}),button=(label,cls,onclick)=>el('button',{class:cls,onclick},label);
for(const stage of ['funding','people']){
 const nodes=[{id:'source',name:'Source',position:{x:25,y:25},canSend:true,removable:true,icons:[],lines:[]},{id:stage==='funding'?'network-fee':'recipient',name:'Recipient',position:{x:500,y:25},canSend:stage==='people',icons:[],lines:[]}],edges=[],layout={};let edits=0,removed=0,changes=0;
 const config={el,button,label:stage,help:'Connect cards',nodes:()=>nodes,edges:()=>edges,layout,editNode:()=>edits++,editEdge:()=>edits++,removeEdge:e=>{edges.splice(edges.indexOf(e),1);removed++;page.redraw()},removeNode:()=>{},changed:()=>changes++,connect:(from,to)=>{edges.push({from,to,label:'10%'});changes++}};
 const page=c.window.WallabySalaryDiagram.view(config),cards=()=>all(page).filter(n=>n.tag==='article'),edgeButton=n=>all(n).find(n=>n.className==='builder-connect');
 assert(!all(page).some(n=>n.className.includes('salary-connect')),'no circle-style source control');
 let source=cards()[0];source.events.click(ev({closest:()=>null}));assert.equal(edits,1,'card centre edits');edgeButton(source).onclick(ev());let destination=cards()[1];destination.events.click(ev({closest:()=>null}));assert.equal(edges.length,1);assert.equal(edges[0].to,nodes[1].id);
 let line=all(page).find(n=>n.attrs.class==='builder-link configured'),p=line.attrs.d;assert(p.includes(' C'));assert(!/[HV]/.test(p));assert(p.startsWith('M275,104 C'),'right edge source');assert(p.endsWith('500,104'),'nearest left edge destination, including fees');
 // Move the destination above the source: attachment switches to top/bottom.
 layout[nodes[1].id]={x:25,y:350};page.redraw();line=all(page).find(n=>n.attrs.class==='builder-link configured');assert(line.attrs.d.startsWith('M150,183 C'));assert(line.attrs.d.endsWith('150,350'));
 const hit=all(page).find(n=>n.attrs.class==='builder-line-hit');hit.events.keydown(ev(hit,{key:' '}));assert.equal(edits,2);all(page).find(n=>n.className.includes('salary-edge-label')).onclick(ev());assert.equal(edits,3,'amount label edits');
 all(page).find(n=>n.className==='builder-dot').onclick(ev());assert.equal(removed,1);assert.equal(edges.length,0);
 source=cards()[0];edgeButton(source).onclick(ev());page.events.keydown(ev(page,{key:'Escape'}));assert(!cards()[0].className.includes('salary-connecting'));
 // Card dragging updates layout and redraws the connected line while moving.
 edges.push({from:'source',to:nodes[1].id,label:'10%'});page.redraw();source=cards()[0];const target={closest:()=>null};source.events.pointerdown(ev(target));source.events.pointermove(ev(target,{clientX:50,clientY:20}));assert.equal(layout.source.x,75);assert.equal(layout.source.y,45);source.events.pointerup();assert(changes>=2);
}
assert.deepEqual({...G.diagramEndpoint({x:0,y:0},{x:500,y:0})},{x:290,y:89,vx:1,vy:0});
console.log('PASS: both Salary stages connect from card borders, edit at centres, use smooth nearest-side arrows, move live with cards, edit labels and lines, remove dots and cancel with Escape.');
