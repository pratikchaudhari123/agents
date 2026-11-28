import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';

// Keep the existing SmartAPI connector as the sole implementation of broker requests.
const { AngelOneService, AngelOneError } = await import(pathToFileURL(process.argv[2]).href);
const service = new AngelOneService(process.env, undefined, undefined, undefined, process.argv[3]);
for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  try {
    const call = JSON.parse(line);
    let data;
    switch (call.action) {
      case 'status': data = await service.validateSession(); break;
      case 'connect': data = await service.connect(call.pin, call.totp); break;
      case 'disconnect': await service.disconnect(); data = service.status(); break;
      case 'nifty':
      case 'sensex': data = await service.getChain(call.expiry, call.action); break;
      default: throw new Error('Unknown action');
    }
    process.stdout.write(JSON.stringify({ ok: true, data }) + '\n');
  } catch (error) {
    const known = error instanceof AngelOneError;
    process.stdout.write(JSON.stringify({
      ok: false, status: known ? error.status : 502,
      error: known ? error.message : 'The local broker connector could not complete the request.',
    }) + '\n');
  }
}
