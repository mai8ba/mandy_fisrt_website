const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../src/app.js'),'utf8');
const products=[{id:'active',price:2,weight:.1,published:true},
  {id:'draft',price:3,weight:.1,published:false},
  {id:'archived',price:4,weight:.1,published:true,archived_at:1}];
const cart=['active','draft','archived','missing'].map(id=>({id,qty:2,price:9,weight:.2}));
const ctx=vm.createContext({products,cart,state:{shippingCountry:'Europe'}});
vm.runInContext(source.slice(source.indexOf('  function cleanColorList('),source.indexOf('  function normalizeAssetUrl(')),ctx);
vm.runInContext(source.slice(source.indexOf('  function shadeOptions('),source.indexOf('  function cartEntriesForProduct(')),ctx);
const start=source.indexOf('  function cartLines()');
const end=source.indexOf('  function shadeOptions(',start);
vm.runInContext(source.slice(start,end),ctx);
assert.deepEqual(Array.from(ctx.cartLines(),p=>p.available),[true,false,false,false]);
assert.equal(ctx.cartTotals().productTotal,4);
assert.equal(ctx.cartTotals().totalWeight,.2);
products[0].colors=['01','warm pink'];
cart[0].color='deleted';
assert.equal(ctx.cartLines()[0].available,false);
cart[0].color='warm pink';
assert.equal(ctx.cartLines()[0].available,true);
cart[0].qty=1.5;
assert.equal(ctx.cartLines()[0].available,false);
cart[0].qty=2;
products[0].price=0;
assert.equal(ctx.cartLines()[0].available,false);
products[0].price=2;
for (const [country,unit,qty,weight,shipping] of [
  ['Europe',.1,7,.7,31.2], ['Europe',.1,60,6,81.4],
  ['Europe',.01,601,8.5,91.8], ['Europe',.01,723,9.5,102.6],
  ['Europe',.01,768,10,108], ['United States',.1,12,1.2,65.4],
  ['United States',.001,4500,4.5,95.85],
]) {
  ctx.state.shippingCountry=country;
  products[0].weight=unit;
  cart[0].qty=qty;
  const totals=ctx.cartTotals();
  assert.equal(totals.shippingWeight,weight);
  assert.equal(totals.shipping,shipping);
}
products.length=0;
assert.equal(ctx.cartTotals().productTotal,0);
assert.equal(ctx.cartTotals().shipping,0);
assert.ok(!source.includes('products = initialProducts;\n      apiOnline = false'));
console.log('PASS: stale cart entries unavailable, excluded from totals; missing catalog cannot estimate shipping');
