#!/usr/bin/env node
/**
 * reverse_proxy.mjs — Mistral Le Chat 对话反代（OpenAI 兼容本地 API，纯协议无浏览器）
 *
 * 核心引擎统一收拢至 magpie-plugin/src/proxy-server.mjs，本文件保留原有启动路径与参数约定：
 *   node reverse_proxy.mjs --config test_pipe_config.json [--port 8799] [--pro-only] [--proxy ...]
 */
import { startProxyServer } from './magpie-plugin/src/proxy-server.mjs';

startProxyServer();
