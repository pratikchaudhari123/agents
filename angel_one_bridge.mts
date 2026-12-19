import { advancePremiumLedger, observePaperQuote } from './premium_mover_ledger.mts';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';
import { liveOptionStream } from './angel_one_options_stream.mts';

// Keep the existing SmartAPI connector as the sole implementation of broker requests.
const { AngelOneService, AngelOneError } = await import(pathToFileURL(process.argv[2]).href);
const service = new AngelOneService(process.env, undefined, undefined, undefined, process.argv[3]);
const socket = createRequire(process.argv[2])('ws');
const ledgerFile=process.argv[4]+'.paper-ledger.json';
const stream = liveOptionStream(process.argv[4], socket, service, {captureSpot:true,
 paperQuote:(market,tick,now)=>observePaperQuote(ledgerFile,market,tick,now),paperAdvance(at,markets,live) {
 const data=Object.fromEntries(Object.entries(markets).map(([k,v])=>[k,v.premium]));
 return advancePremiumLedger(ledgerFile,at,data,'LIVE',live);
}});
for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  try {
    const call = JSON.parse(line);
    let data;
    switch (call.action) {
      case 'status': data = await service.validateSession(); if (!data.session_valid) stream.stop('Reconnect Angel One in Jarvis first.'); break;
      case 'connect': stream.stop('Angel One session changed.'); data = await service.connect(call.pin, call.totp); break;
      case 'disconnect': stream.stop(); await service.disconnect(); data = service.status(); break;
      case 'stream_start': data = stream.start(call.market); break;
      case 'stream_stop': stream.stop(); data = { state: 'stopped' }; break;
      case 'nifty':
      case 'sensex': data = await service.getChain(call.expiry, call.action); break;
      default: throw new Error('Unknown action');
    }
    process.stdout.write(JSON.stringify({ ok: true, data }) + '\n');
  } catch (error) {
    const known = error instanceof AngelOneError;
    if (known && error.status === 401) stream.stop('Reconnect Angel One in Jarvis first.');
    process.stdout.write(JSON.stringify({
      ok: false, status: known ? error.status : 502,
      error: known ? error.message : 'The local broker connector could not complete the request.',
    }) + '\n');
  }
}
stream.stop();
