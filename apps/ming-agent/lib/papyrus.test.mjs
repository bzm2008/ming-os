import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { callPapyrus, installedPapyrusTools } from './papyrus.mjs';

function stub(reply, inspect) {
  return (program, args, opts) => {
    const child = new EventEmitter();
    child.stdin = new PassThrough();
    child.stdout = new PassThrough();
    child.kill = () => {};
    const input = [];
    child.stdin.on('data', chunk => input.push(chunk));
    child.stdin.on('finish', () => {
      inspect(program, args, opts, JSON.parse(Buffer.concat(input)));
      child.stdout.write(JSON.stringify(reply));
      child.emit('close', reply.ok ? 0 : 1);
    });
    return child;
  };
}

test('uses stdin, fixed local launcher and minimal environment', async () => {
  const draft = {id:'test', kind:'pptx', title:'项目汇报'};
  const value = await callPapyrus('get', {id:'test'}, undefined, stub(
    {version:1,ok:true,result:draft}, (program,args,opts,input) => {
      assert.equal(program, '/usr/bin/papyrus-workbench');
      assert.deepEqual(args,['get']);
      assert.deepEqual(input,{id:'test'});
      assert.equal(opts.env.SILICONFLOW_API_KEY, undefined);
      assert.equal(opts.env.MING_SCA_SESSION_KEY, undefined);
    }));
  assert.deepEqual(value,draft);
});

test('rejects unsupported commands and a rejected local response', async () => {
  await assert.rejects(callPapyrus('delete',{},undefined,()=>assert.fail()),/not allowed/);
  await assert.rejects(callPapyrus('get',{id:'unknown'},undefined,stub(
    {version:1,ok:false,error:'找不到该文档'},()=>{})),/找不到该文档/);
});

test('lists all Papyrus agent tools only when the local workbench is installed', () => {
  assert.deepEqual(installedPapyrusTools(() => false), []);
  assert.deepEqual(installedPapyrusTools(() => true), [
    'papyrus_create', 'papyrus_export', 'papyrus_list', 'papyrus_propose', 'papyrus_read',
  ]);
});
