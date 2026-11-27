import test from 'node:test';
import assert from 'node:assert/strict';
import {clientErrorMessage} from '../public/error-utils.mjs';

test('maps browser network failures to a recoverable Chinese message', () => {
  assert.equal(clientErrorMessage(new TypeError('Failed to fetch')), '暂时无法连接服务，请检查网络后重试。');
  assert.equal(clientErrorMessage({name: 'TimeoutError'}), '请求超时，请稍后重试。');
});

test('preserves useful server messages and maps internal codes', () => {
  assert.equal(clientErrorMessage(new Error('SCA 登录已过期，请重新登录。')), 'SCA 登录已过期，请重新登录。');
  assert.equal(clientErrorMessage(new Error('sca_metadata_unavailable')), '主站套餐与模型暂时无法读取。');
  assert.equal(clientErrorMessage(undefined, '自定义提示'), '自定义提示');
});
