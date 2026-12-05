#!/usr/bin/env node
/**
 * sidecar.mjs — 抖音控制台受管 Claude 反代子进程入口。
 * 复用 src/serve.mjs 的 supervisor，支持 DATA_DIR 隔离、优雅退出与管理员触发热更新。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { supervise } from './src/serve.mjs';

const root = path.dirname(fileURLToPath(import.meta.url));
const dataDir = path.resolve(process.env.DATA_DIR || root);
fs.mkdirSync(dataDir, { recursive: true });

await supervise({
  root,
  env: {
    ...process.env,
    HOST: process.env.HOST || '127.0.0.1',
    PORT: process.env.PORT || '8787',
    DATA_DIR: dataDir,
    GATEWAY_UPDATE_CHECK: process.env.GATEWAY_UPDATE_CHECK ?? '0',
  },
  onReady(info) {
    console.log(`[claude-sidecar] READY host=127.0.0.1 port=${process.env.PORT || '8787'} version=${info?.version || ''}`);
  },
});
