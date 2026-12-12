const fs=require('fs'),vm=require('vm'),path=require('path'),assert=require('assert'),{N,all}=require('./dom_fixture.cjs'),root=path.resolve(process.argv[2]);
const V=require(root+'/builder_values.js'),source=fs.readFileSync(root+'/builder.js','utf8'),salary=fs.readFileSync(root+'/salary.js','utf8'),css=fs.readFileSync(root+'/style.css','utf8');
const el=(...args)=>{const n=new N(...args);n.style={};n.dataset={};n.focus=()=>{};n.select=()=>{};return n;};
const context={V,el,FEE_ID:'network-fee',editor:null,d:{edges:[]},lockedEdge:()=>false,c:{calculationOnly:false},wallet:({id})=>({name:id}),canvas:el('div'),syncNext:()=>{},spendability:async()=>({blocked:false}),previewEditor:()=>{},closeEditor:()=>{},commitEditor:()=>{},cash:String,toast:()=>{},setTimeout:()=>1,clearTimeout:()=>{}};vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('function openEditor('),source.indexOf("canvas.addEventListener('pointermove'",source.indexOf('function openEditor('))),context);
for(const [amount,head,tail]of [['0','0.00','0'],['347276','0.00','347,276'],['1000000','0.01','0'],['123456789','1.23','456,789']]){
 const edge={from:'source',to:'target',amount_sats:amount,fee_rate:'0'};context.d.edges=[edge];context.editor=null;context.openEditor(edge,{x:200,y:200});const form=context.editor,fields=all(form),pipe=fields.find(n=>n.className==='builder-pipe-input');
 assert(pipe,'amount entry is a pipe control');assert.deepEqual(pipe.children.filter(x=>x.tag==='span').map(x=>x.children.join('')),['₿','|','sats']);
 assert.equal(fields.find(n=>n.name==='amount-head').value,head);assert.equal(fields.find(n=>n.name==='amount-tail').value,tail);
 form._syncAmount('1');assert.equal(fields.find(n=>n.name==='amount-head').value,'0.00');assert.equal(fields.find(n=>n.name==='amount-tail').value,'1');
 assert(!fields.some(n=>n.hidden),'zero Bitcoin portion stays visible even after amount updates');
}
assert(!css.includes('.builder-pipe-input.compact'),'no focus-dependent rule hides any entry portion');
// Exercise the same calculation selection and edge labels used by Salary view.
const app=fs.readFileSync(root+'/app.js','utf8'),c={Intl,inputs:{sources:[{id:'source'},{id:'fund'}],distribution_id:'distributor',fee_edges:[]},result:null};vm.createContext(c);vm.runInContext(app.slice(app.indexOf('function btc('),app.indexOf('const initial=')),c);vm.runInContext(salary.slice(salary.indexOf('function fundingAmount('),salary.indexOf('function view(c)')),c);vm.runInContext(salary.slice(salary.indexOf('function fundingEdges('),salary.indexOf('function peopleNodes(')),c);
assert.equal(c.fundingEdges()[0].label,'Calculating…');
c.result={funding_paydays:[{sources:[{id:'source',btc:'0.00347276'}]}],funding_template:{ready:false}};
let edges=c.fundingEdges();assert.equal(edges[0].label,'347,276 sats');assert.equal(edges[1].label,'0 sats');assert(edges.every(e=>e.fixed));
c.result.funding_template={ready:true,payments:{source:'0.00347012',fund:'0.01000001'}};edges=c.fundingEdges();assert.equal(edges[0].label,'347,012 sats','uses net send after fee, not gross funding');assert.equal(edges[1].label,'₿0.01 | 1 sats');
vm.runInContext(fs.readFileSync(root+'/builder_values.js','utf8'),c);c.window={WallabyBuilderValues:c.WallabyBuilderValues};c.document={createElementNS:(_,tag)=>el(tag)};vm.runInContext(fs.readFileSync(root+'/salary_diagram.js','utf8'),c);N.prototype.getAttribute=function(k){return this.attrs[k]};
const page=c.window.WallabySalaryDiagram.view({el,button:(label,cls,onclick)=>el('button',{class:cls,onclick},label),label:'Funding',help:'',layout:{},nodes:()=>[{id:'source',name:'Source',icons:[],lines:[],position:{x:0,y:0}},{id:'distributor',name:'Distributor',icons:[],lines:[],position:{x:400,y:0}}],edges:()=>[edges[0]],editEdge:()=>{throw Error('calculated funding must not be editable')}});
const label=all(page).find(n=>n.className==='salary-edge-label');assert.equal(label.tag,'span');assert.equal(label.children[0],'347,012 sats');assert(!label.onclick&&!label.events.click);assert(!all(page).some(n=>n.attrs.class==='builder-line-hit'||n.className==='builder-dot'));
console.log('PASS: full pipe amount entry at zero/small/large values and on updates; calculated funding labels before/after fees, zero allocations, pipe threshold and non-interactive fixed arrows.');
