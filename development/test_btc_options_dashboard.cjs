const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync('static/dashboard.js','utf8');
const ctx=vm.createContext({});
vm.runInContext(source.slice(source.indexOf('const BTC_OPTION_FEED='),source.indexOf('pagesView.btc=()=>{')),ctx);
const now=Date.parse('2026-12-06T15:00:00Z');
const row={symbol:'C-BTC-45000-071226',contract_type:'call_options',underlying_asset_symbol:'BTC',
 product_trading_status:'operational',strike_price:'45000',timestamp:now*1000,oi_contracts:'0',
 quotes:{best_bid:'18',best_ask:'19'}};
const out=ctx.normalizeBtcOptionChain({success:true,result:[row,row,
 {...row,symbol:'C-BTC-45000-051226'},
 {...row,symbol:'C-BTC-45000-311126'},
 {...row,underlying_asset_symbol:'ETH'},
 {...row,symbol:'P-BTC-45000-071226',contract_type:'put_options',timestamp:(now-46000)*1000,quotes:{best_bid:'19',best_ask:'18'}}]},now);
assert.equal(out.rows.length,2);
assert.equal(out.rows[0].oi,0);
assert.equal(out.rows[1].ask,null);
assert.equal(ctx.btcOptionTickerFresh(out.rows[1].at,now),false);
assert.equal(ctx.btcOptionTickerFresh(now+1,now),false);
assert.equal(ctx.btcOptionTickerFresh(null,now),false);
assert.throws(()=>ctx.normalizeBtcOptionChain({success:false,result:[row]},now));
console.log('BTC chain: expiry, deduplication, quote integrity and freshness passed');
