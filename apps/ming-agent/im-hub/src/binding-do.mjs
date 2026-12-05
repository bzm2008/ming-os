import { DurableObject } from 'cloudflare:workers';

export class BindingDO extends DurableObject {
  async fetch(request) {
    if (request.method === 'POST' && new URL(request.url).pathname.endsWith('/initialize')) {
      const value = await request.json();
      await this.ctx.storage.put('binding', {...value, status: 'pending'});
      return Response.json(await this.snapshot());
    }
    const current = await this.snapshot();
    if (!current) return Response.json({error: 'not_found'}, {status: 404});
    if (request.method === 'GET') return Response.json(current);
    if (request.method === 'POST' && new URL(request.url).pathname.endsWith('/cancel')) {
      await this.ctx.storage.put('binding', {...current, status: 'cancelled'});
      return Response.json(await this.snapshot());
    }
    if (request.method === 'DELETE') {
      await this.ctx.storage.put('binding', {...current, status: 'disconnected'});
      return Response.json(await this.snapshot());
    }
    return new Response('method not allowed', {status: 405});
  }

  async snapshot() {
    const value = await this.ctx.storage.get('binding');
    if (!value) return null;
    return {...value, binding_id: this.ctx.id.toString()};
  }
}
