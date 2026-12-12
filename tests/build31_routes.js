const assert=require('assert'),path=require('path'),V=require(path.resolve(process.argv[2],'builder_values.js'));
for(const [w,h]of [[290,178],[250,158]]){
 const nodes=[{id:'source',x:100,y:20},{id:'fee',x:150,y:420},{id:'tax',x:650,y:420}];
 // Force both destinations onto the bottom side as in the reported layout.
 nodes[2].x=500;nodes[2].y=600;
 const edges=[{id:'tax',from:'source',to:'tax',amount_sats:'255700'},{id:'fee',from:'source',to:'fee',amount_sats:'205'}],before=JSON.stringify({nodes,edges});
 const routes=V.diagramRoutes(nodes,edges,w,h),tax=routes.find(r=>r.edge.id==='tax'),fee=routes.find(r=>r.edge.id==='fee');assert.equal(tax.a.vy,1);assert.equal(fee.a.vy,1);assert(fee.a.x<tax.a.x,'left destination gets left source port');
 const reversed=V.diagramRoutes(nodes,[...edges].reverse(),w,h);for(const r of routes){const other=reversed.find(x=>x.edge.id===r.edge.id);assert.deepEqual(r.a,other.a);assert.deepEqual(r.b,other.b);assert.equal(r.edge.amount_sats,edges.find(e=>e.id===r.edge.id).amount_sats);}
 assert.equal(JSON.stringify({nodes,edges}),before);
 const incoming=V.diagramRoutes([{id:'low',x:0,y:300},{id:'high',x:0,y:0},{id:'dest',x:800,y:140}],[{from:'low',to:'dest'},{from:'high',to:'dest'}],w,h);assert(incoming[1].b.y<incoming[0].b.y,'incoming ports follow source positions');
}
console.log('PASS: shared routing orders incoming and outgoing ports spatially in both builders, independent of edge insertion order; diagram values unchanged.');
