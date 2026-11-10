# -*- coding: utf-8 -*-
"""DeepSeek 网页端 SSE 流解析 → OpenAI chat.completion.chunk 格式。

DeepSeek completion 接口返回 SSE 流(来自 HAR 分析):

  event: ready
  data: {"request_message_id":1,"response_message_id":2,"model_type":"default"}

  event: update_file / update_session / title / close ...

  data: {"v": {...完整 response 对象...}}                           # 全量快照
  data: {"p":"response/fragments/-1/content","o":"APPEND","v":"文字"}  # 内容追加
  data: {"v":"文字"}                                                 # 继承上一条 p/o
  data: {"p":"response/fragments","o":"APPEND","v":[{id,type,...}]}  # 追加 fragment
  data: {"p":"response/fragments/-1/results","o":"SET","v":[...]}    # 搜索结果
  data: {"p":"response","o":"BATCH","v":[{...},...]}                 # 批量补丁
  data: {"p":"response/status","o":"SET","v":"FINISHED"}            # 完成

fragment.type:
  THINK      -> 思考链, 映射为 reasoning_content
  RESPONSE   -> 正文, 映射为 content
  TOOL_SEARCH / TOOL_OPEN -> 联网搜索/打开链接, 内容忽略
  TIP        -> 提示(如"本回答由 AI 生成"), 忽略
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Iterator, Optional

# ---------------------------------------------------------------- SSE 原始解析
def iter_sse_events(text: str) -> Iterator[tuple[str, str]]:
    """把 SSE 文本解析为 (event, data) 序列。data 多行时以 \\n 拼接。"""
    event = "message"
    data_lines: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue  # 注释行
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
    if data_lines:
        yield event, "\n".join(data_lines)


# ---------------------------------------------------------------- JSON Patch 应用
_CONTENT_RE = re.compile(r"^response/fragments/(?:-1|-)/content$")
# 正文引用标记 [reference:N] -> API 输出时移除
_REF_RE = re.compile(r"\[reference:\d+\]")


def _clean_refs(s):
    return _REF_RE.sub("", s) if s else s


def _batch_content_deltas(state: "DSState", v: list) -> list[tuple[str, str]]:
    """从 fragments/-1 级 BATCH(p 恰为 fragments/-1 或 fragments/-, 无字段后缀)的子补丁中
    提取内容增量, 返回 [(kind, text), ...]。kind 为 "think" 或 "content"。
    必须在 state.apply(obj) 之前调用(需要 mutate 前的 frag_type)。"""
    frag_type = state.last_type()
    if frag_type not in ("THINK", "RESPONSE"):
        return []
    kind = "think" if frag_type == "THINK" else "content"
    out = []
    for sub in (v or []):
        if sub.get("p") == "content" and sub.get("o") in (None, "APPEND") and sub.get("v"):
            text = sub["v"] if kind == "think" else _clean_refs(sub["v"])
            out.append((kind, text))
    return out


class DSState:
    """跟踪 response 对象中与转换相关的状态。"""

    def __init__(self):
        self.fragments: list[dict] = []
        self.status: str = "WIP"

    def last_type(self) -> Optional[str]:
        return self.fragments[-1].get("type") if self.fragments else None

    def apply(self, obj: dict):
        """应用一条 data 事件(JSON Patch), 维护 fragments/status。"""
        if not isinstance(obj, dict):
            return
        # 全量快照: {"v": {"response": {...}}}
        v = obj.get("v")
        if "p" not in obj and isinstance(v, dict) and "response" in v:
            snap = v["response"]
            if isinstance(snap, dict):
                if isinstance(snap.get("fragments"), list):
                    self.fragments = snap["fragments"]
                if "status" in snap:
                    self.status = snap["status"]
            return

        p = obj.get("p", "")
        o = obj.get("o")
        v = obj.get("v")

        # response 整树 BATCH: 内部每个子补丁是相对路径
        if p == "response" and o == "BATCH" and isinstance(v, list):
            for sub in v:
                self._apply_rel(sub.get("p", ""), sub.get("o"), sub.get("v"))
            return

        if p == "response/fragments" and o == "SET":
            # 整体替换 fragments 数组(如重置片段列表), 不再追加
            self.fragments = list(v or [])
            return

        if p == "response/fragments" and o == "APPEND":
            # 直接追加 fragment 数组
            for frag in (v or []):
                self.fragments.append(frag)
            return

        if p in ("response/fragments/-1", "response/fragments/-") and o == "BATCH" and isinstance(v, list):
            # 真实协议里最高频的 BATCH 载体路径, 恰好没有尾斜杠, 不能被下面的 startswith 分支接住
            self._apply_last_batch(v)
            return

        if p.startswith("response/fragments/-1/") or p.startswith("response/fragments/-/"):
            self._apply_last(p, o, v)
            return

        if p == "response/fragments" and isinstance(v, list):
            # 无显式 op(继承上一条, 如 TIP 提示)时: 追加去重
            for f in (v or []):
                if f not in self.fragments:
                    self.fragments.append(f)
            return

        if p == "response/status" and o == "SET":
            self.status = v

    def _apply_rel(self, rel: str, o: Optional[str], v):
        if rel == "fragments" and o == "APPEND":
            for frag in (v or []):
                self.fragments.append(frag)
        elif rel == "has_pending_fragment":
            pass
        elif rel == "status" and o == "SET":
            self.status = v

    def _apply_last(self, p: str, o: Optional[str], v):
        """作用于最后一个 fragment 的补丁: fragments/-1/<field>(兼容 -/ 前缀)。"""
        if not self.fragments:
            return
        frag = self.fragments[-1]
        if p.startswith("response/fragments/-1/"):
            field = p[len("response/fragments/-1/"):]
        else:
            field = p[len("response/fragments/-/"):]
        if o == "APPEND" and field == "content":
            frag["content"] = (frag.get("content") or "") + (v or "")
        elif field == "content":
            frag["content"] = v
        elif field == "status":
            frag["status"] = v
        elif field == "results":
            frag["results"] = v
        elif field == "references":
            frag["references"] = v
        elif field == "elapsed_secs":
            frag["elapsed_secs"] = v
        elif o == "BATCH" and isinstance(v, list):
            # 防御性兜底: 正常情况下 fragments/-1 级 BATCH 在 apply() 里已被前置分支接住,
            # 走不到这里(p 此时带字段后缀, 与前置分支互斥); 保留以防路径变体。
            self._apply_last_batch(v)

    def _apply_last_batch(self, v):
        """fragments/-1 级 BATCH(p 恰为 fragments/-1 或 fragments/-, 无字段后缀)的子补丁:
        逐个应用到最后一个 fragment。字段语义与上面按字段路径的分支保持一致。"""
        if not self.fragments:
            return
        frag = self.fragments[-1]
        for sub in (v or []):
            sf = sub.get("p", "")
            so = sub.get("o")
            sv = sub.get("v")
            if sf == "content":
                if so == "APPEND":
                    frag["content"] = (frag.get("content") or "") + (sv or "")
                else:
                    frag["content"] = sv
            elif sf == "references":
                frag["references"] = sv
            elif sf == "status":
                frag["status"] = sv
            elif sf == "results":
                frag["results"] = sv
            elif sf == "elapsed_secs":
                frag["elapsed_secs"] = sv


# ---------------------------------------------------------------- 流式转换(真流式)
class SSEStreamFeed:
    """把流式文本块按 \n\n 切分为完整 SSE 事件并回调。"""

    def __init__(self, on_event):
        self._buf = ""
        self._on_event = on_event

    def feed(self, chunk: str):
        self._buf += chunk
        while True:
            idx = self._buf.find("\n\n")
            if idx < 0:
                break
            ev_text = self._buf[:idx]
            self._buf = self._buf[idx + 2:]
            self._on_event(ev_text)

    def flush(self):
        if self._buf.strip():
            self._on_event(self._buf)
            self._buf = ""


def _make_openai_processor(model: str, stream: bool,
                          emit):
    """构造逐事件处理器: 输入 SSE 事件文本, 输出 OpenAI chunk(通过 emit 回调)。

    emit(delta: dict, finish_reason: str|None) 用于输出; 返回 (finish_event_count)。
    """
    state = DSState()
    last_path: Optional[str] = None
    last_op: Optional[str] = None
    seen_frags: set = set()
    finished = False

    def ingest_fragments(frags: list):
        for frag in frags or []:
            fid = frag.get("id")
            if fid in seen_frags:
                continue
            seen_frags.add(fid)
            c = frag.get("content")
            if not c:
                continue
            if frag.get("type") == "THINK":
                emit({"reasoning_content": c}, None)
            elif frag.get("type") == "RESPONSE":
                emit({"content": _clean_refs(c)}, None)

    def handle(event_text: str):
        nonlocal last_path, last_op, finished
        for event, data in iter_sse_events(event_text):
            if event not in ("message", "ready"):
                continue
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if "p" not in obj and isinstance(obj.get("v"), dict) and "response" in obj["v"]:
                snap = obj["v"]["response"]
                if isinstance(snap.get("fragments"), list):
                    ingest_fragments(snap["fragments"])
                state.apply(obj)
                # 快照本身可能就是终态(续聊/重建后的完整回放): 没有后续增量事件,
                # 若不在此收尾, 客户端会拿到空回答且 finish_reason=length。
                if isinstance(snap, dict) and snap.get("status") == "FINISHED":
                    emit({"content": ""}, "stop")
                    finished = True
                continue
            if "p" in obj:
                last_path = obj["p"]
                if "o" in obj:
                    last_op = obj["o"]
            elif "v" not in obj:
                continue
            p = last_path or ""
            o = last_op
            v = obj.get("v")
            if p == "response/fragments" and o == "APPEND" and isinstance(v, list):
                ingest_fragments(v)
                state.apply(obj)
                continue
            if p == "response" and o == "BATCH" and isinstance(v, list):
                for sub in v:
                    if sub.get("p") == "fragments" and sub.get("o") == "APPEND":
                        ingest_fragments(sub.get("v") or [])
            if p in ("response/fragments/-1", "response/fragments/-") and o == "BATCH" and isinstance(v, list):
                for kind, text in _batch_content_deltas(state, v):
                    if kind == "think":
                        emit({"reasoning_content": text}, None)
                    else:
                        emit({"content": text}, None)
                state.apply(obj)
                continue
            if _CONTENT_RE.match(p) and (o in (None, "APPEND", "SET")) and v:
                frag_type = state.last_type()
                if frag_type == "THINK":
                    emit({"reasoning_content": v}, None)
                elif frag_type == "RESPONSE":
                    emit({"content": _clean_refs(v)}, None)
            state.apply(obj)
            if p == "response/status" and o == "SET" and v == "FINISHED":
                emit({"content": ""}, "stop")
                finished = True

    return handle, (lambda: finished)


def _has_stop_chunk(out: list) -> bool:
    """out 中是否已产出 finish_reason 非 None 的 chunk(即结束 chunk)。"""
    return any(c["choices"][0]["finish_reason"] for c in out)


def iter_openai_chunks_streaming(chunk_iter, model: str = "deepseek-chat",
                                 stream: bool = True, tools_active: bool = False) -> Iterator[dict]:
    """真流式: 逐块消费上游 SSE 文本, 实时输出 OpenAI chunk。

    收到 FINISHED 并产出结束 chunk 后, 继续消费到上游流关闭(不再产出 chunk):
    保证调用方的 _tee 收集完整原文(含 FINISHED 之后的尾部事件, 如 token 上报)。

    tools_active=True 时正文 content 不实时输出, 先缓冲到 FINISHED 时统一判定是否为工具调用
    (DeepSeek 协议在 FINISHED 之前无法预知一段文字会不会是工具调用 JSON); reasoning_content
    不受影响, 照常实时输出。若上游中途断流从未见过 FINISHED, 缓冲区内容原样补发为 content,
    不静默丢弃。tools_active=False(默认)时行为与此前完全一致, 逐块实时输出。
    """
    if stream:
        out: list[dict] = []
        buffered_content: list[str] = []

        def emit(delta, finish):
            if tools_active and "content" in delta:
                buffered_content.append(delta["content"] or "")
                return
            out.append(_chunk(model, delta, finish))

        handle, is_finished = _make_openai_processor(model, stream, emit)
        feed = SSEStreamFeed(handle)

        def drain_buffer():
            joined = "".join(buffered_content)
            buffered_content.clear()
            if is_finished() and joined:
                calls = parse_tool_calls(joined)
                if calls:
                    for c in calls:
                        yield _chunk(model, {"tool_calls": [{
                            "index": c["index"], "id": c["id"], "type": "function",
                            "function": {"name": c["function"]["name"], "arguments": ""},
                        }]}, None)
                    for c in calls:
                        yield _chunk(model, {"tool_calls": [{
                            "index": c["index"],
                            "function": {"arguments": c["function"]["arguments"]},
                        }]}, None)
                    yield _chunk(model, {}, "tool_calls")
                    return
            if joined:
                yield _chunk(model, {"content": joined}, None)
            yield _chunk(model, {"content": ""}, "stop" if is_finished() else "length")

        stopped = False
        for chunk in chunk_iter:
            out.clear()
            feed.feed(chunk)
            if stopped:
                continue            # 结束 chunk 已产出: 仅继续收集原文
            yield from out
            if tools_active:
                if is_finished():
                    yield from drain_buffer()
                    stopped = True
            elif _has_stop_chunk(out):
                stopped = True
        if not stopped:
            out.clear()
            feed.flush()
            if tools_active:
                yield from drain_buffer()
            else:
                yield from out
                if not _has_stop_chunk(out):
                    yield _chunk(model, {"content": ""}, "stop" if is_finished() else "length")
    else:
        yield from iter_openai_chunks("".join(chunk_iter), model=model, stream=False,
                                      tools_active=tools_active)


# ---------------------------------------------------------------- 流式转换
def iter_openai_chunks(sse_text: str, model: str = "deepseek-chat",
                       stream: bool = True, tools_active: bool = False) -> Iterator[dict]:
    """把 DeepSeek SSE 流转换为 OpenAI chat.completion(.chunk) 增量。

    stream=True  : 逐 chunk 产出(OpenAI SSE 流)
    stream=False : 聚合为单个 chat.completion 对象
    tools_active=True 时, 若聚合文本命中 parse_tool_calls, message/最后一个 chunk 改为
    tool_calls 形态, finish_reason 覆盖为 "tool_calls"(优先级高于 stop/length)。
    """
    state = DSState()
    chunks: list[dict] = []
    text_buf: list[str] = []
    reason_buf: list[str] = []
    last_path: Optional[str] = None
    last_op: Optional[str] = None
    finished = False
    saw_finished_event = False     # 仅在真正收到 FINISHED 时置 True, 用于区分 stop/length
    seen_frags: set = set()

    def ingest_fragments(frags: list):
        """提取新 fragment 自带的初始 content。"""
        for frag in frags or []:
            fid = frag.get("id")
            if fid in seen_frags:
                continue
            seen_frags.add(fid)
            c = frag.get("content")
            if not c:
                continue
            if frag.get("type") == "THINK":
                emit_reasoning(c)
            elif frag.get("type") == "RESPONSE":
                emit_content(_clean_refs(c))

    def emit_content(s: str):
        # 无论 stream 与否都写入 text_buf: stream=True 时供 finish() 收尾判定 tool_calls 用
        text_buf.append(s)
        if stream:
            chunks.append(_chunk(model, {"content": s}, None))

    def emit_reasoning(s: str):
        if stream:
            chunks.append(_chunk(model, {"reasoning_content": s}, None))
        else:
            reason_buf.append(s)

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        if stream:
            if tools_active:
                calls = parse_tool_calls("".join(text_buf))
                if calls:
                    for c in calls:
                        chunks.append(_chunk(model, {"tool_calls": [{
                            "index": c["index"], "id": c["id"], "type": "function",
                            "function": {"name": c["function"]["name"], "arguments": ""},
                        }]}, None))
                    for c in calls:
                        chunks.append(_chunk(model, {"tool_calls": [{
                            "index": c["index"],
                            "function": {"arguments": c["function"]["arguments"]},
                        }]}, None))
                    chunks.append(_chunk(model, {}, "tool_calls"))
                    return
            chunks.append(_chunk(model, {"content": ""}, "stop" if saw_finished_event else "length"))
        else:
            chunks.append(None)  # 占位, 最后组装

    for event, data in iter_sse_events(sse_text):
        if event not in ("message", "ready"):
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        # 快照
        if "p" not in obj and isinstance(obj.get("v"), dict) and "response" in obj["v"]:
            snap = obj["v"]["response"]
            if isinstance(snap.get("fragments"), list):
                ingest_fragments(snap["fragments"])
            state.apply(obj)
            # 快照即终态时(无后续增量事件)按 FINISHED 收尾, 避免空回答/误判 length
            if isinstance(snap, dict) and snap.get("status") == "FINISHED":
                saw_finished_event = True
                finish()
            continue

        # 继承上一条 path/op(仅显式给出 o 时更新 op)
        if "p" in obj:
            last_path = obj["p"]
            if "o" in obj:
                last_op = obj["o"]
        elif "v" not in obj:
            continue
        p = last_path or ""
        o = last_op
        v = obj.get("v")

        # 新 fragment 追加(自带初始 content)
        if p == "response/fragments" and o == "APPEND" and isinstance(v, list):
            ingest_fragments(v)
            state.apply(obj)
            continue
        if p == "response" and o == "BATCH" and isinstance(v, list):
            for sub in v:
                if sub.get("p") == "fragments" and sub.get("o") == "APPEND":
                    ingest_fragments(sub.get("v") or [])
        if p in ("response/fragments/-1", "response/fragments/-") and o == "BATCH" and isinstance(v, list):
            for kind, text in _batch_content_deltas(state, v):
                if kind == "think":
                    emit_reasoning(text)
                else:
                    emit_content(text)
            state.apply(obj)
            continue

        # 内容追加
        if _CONTENT_RE.match(p) and (o in (None, "APPEND", "SET")) and v:
            frag_type = state.last_type()
            if frag_type == "THINK":
                emit_reasoning(v)
            elif frag_type == "RESPONSE":
                emit_content(_clean_refs(v))
            # 其他类型(TOOL_*)内容忽略
            state.apply(obj)
            continue

        # 完成
        if p == "response/status" and o == "SET" and v == "FINISHED":
            state.apply(obj)
            saw_finished_event = True
            finish()
            continue

        state.apply(obj)

    # 流式: 若未收到 FINISHED 也补发结束(saw_finished_event 仍为 False, finish() 内用 "length")
    if stream and chunks and chunks[-1]["choices"][0]["finish_reason"] is None:
        finish()

    if stream:
        return iter(chunks)

    # 非流式聚合
    final = {
        "id": "chatcmpl-dsproxy",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": "".join(text_buf) or None,
            },
            "finish_reason": "stop" if saw_finished_event else "length",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    if reason_buf:
        final["choices"][0]["message"]["reasoning_content"] = "".join(reason_buf)
    if tools_active:
        calls = parse_tool_calls("".join(text_buf))
        if calls:
            final["choices"][0]["message"] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [{k: v for k, v in c.items() if k != "index"} for c in calls],
            }
            final["choices"][0]["finish_reason"] = "tool_calls"
    return iter([final])


def _chunk(model: str, delta: dict, finish_reason: Optional[str]) -> dict:
    return {
        "id": "chatcmpl-dsproxy",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "delta": delta,
            "finish_reason": finish_reason,
        }],
    }


# ---------------------------------------------------------------- tool_calls 解析
# DeepSeek 网页端没有原生 function calling: tools 定义拼进 prompt(build_tools_prompt, 在
# recording.py), 模型只能把调用写进正文文本里, 这里负责从文本中把它抠出来。
_TOOLCALL_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _iter_braced_json(text: str):
    """扫描文本, 依次产出所有花括号配平的候选 JSON 片段(跳过字符串内的花括号)。"""
    i, n = 0, len(text)
    while i < n:
        start = text.find("{", i)
        if start < 0:
            return
        depth = 0
        in_str = False
        esc = False
        end = -1
        for j in range(start, n):
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = j
                    break
        if end < 0:
            return                  # 花括号不配平: 后面不会再有更好的候选了
        yield text[start:end + 1]
        i = end + 1


def _try_parse_json_candidates(raw: str):
    """依次尝试原文 / 去掉尾随逗号 / 单引号转双引号, 返回第一个 json.loads 成功的结果。"""
    comma_fixed = _TRAILING_COMMA_RE.sub(r"\1", raw)
    candidates = [raw, comma_fixed]
    quoted = comma_fixed.replace("'", '"')
    if quoted != comma_fixed:
        candidates.append(quoted)
    for cand in candidates:
        try:
            return json.loads(cand)
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _valid_tool_calls_shape(obj) -> Optional[list]:
    """顶层须是 {"tool_calls": [...]}, tool_calls 非空且每项是带 name 键的 dict。"""
    if not isinstance(obj, dict):
        return None
    calls = obj.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        return None
    for c in calls:
        if not isinstance(c, dict) or "name" not in c:
            return None
    return calls


def parse_tool_calls(text: str) -> Optional[list]:
    """从模型输出文本中提取工具调用(容错: ```json 围栏/自然语言包裹/裸花括号/尾随逗号/单引号)。

    未找到合法的 {"tool_calls": [...]} 结构时返回 None(不抛异常、不返回空列表), 供
    endpoints.py(/v1/messages、/v1/responses, 它们不走 iter_openai_chunks*, 需要直接调用)
    与本文件的 iter_openai_chunks* 共用同一套判定。
    """
    if not text or "tool_calls" not in text:
        return None

    raw_calls = None
    for m in _TOOLCALL_FENCE_RE.finditer(text):
        raw_calls = _valid_tool_calls_shape(_try_parse_json_candidates(m.group(1)))
        if raw_calls:
            break
    if not raw_calls:
        for cand in _iter_braced_json(text):
            raw_calls = _valid_tool_calls_shape(_try_parse_json_candidates(cand))
            if raw_calls:
                break
    if not raw_calls:
        return None

    out = []
    for idx, c in enumerate(raw_calls):
        args = c.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.dumps(json.loads(args), ensure_ascii=False)
            except (json.JSONDecodeError, ValueError):
                pass                # 模型给的字符串本身不是合法 JSON: 原样保留(仍是 str 类型)
        else:
            args = json.dumps(args, ensure_ascii=False)
        out.append({
            "id": "call_" + uuid.uuid4().hex[:20],
            "index": idx,
            "type": "function",
            "function": {"name": c.get("name"), "arguments": args},
        })
    return out


def extract_total_tokens(sse_text: str) -> int:
    """从 SSE 流的 accumulated_token_usage 提取总 token 数(取最后一次上报值, 无则 0)。

    上游在流式过程中多次上报且值单调递增, 取最后一条才是完整的 token 总量。
    """
    total = 0
    for event, data in iter_sse_events(sse_text):
        if event not in ("message", "ready"):
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        p = obj.get("p")
        o = obj.get("o")
        v = obj.get("v")
        if p == "response" and o == "BATCH" and isinstance(v, list):
            for sub in v:
                if sub.get("p") == "accumulated_token_usage" and isinstance(sub.get("v"), (int, float)):
                    total = int(sub["v"])
        elif p == "response/accumulated_token_usage" and isinstance(v, (int, float)):
            total = int(v)
    return total


# ---------------------------------------------------------------- 纯文本提取
def extract_text_and_reasoning(sse_text: str) -> tuple[str, str]:
    """从 SSE 流提取 (正文文本, 思考文本)。"""
    state = DSState()
    text_parts: list[str] = []
    think_parts: list[str] = []
    last_path: Optional[str] = None
    last_op: Optional[str] = None
    seen_frags: set = set()

    def ingest(frags: list):
        for frag in frags or []:
            fid = frag.get("id")
            if fid in seen_frags:
                continue
            seen_frags.add(fid)
            c = frag.get("content")
            if not c:
                continue
            if frag.get("type") == "THINK":
                think_parts.append(c)
            elif frag.get("type") == "RESPONSE":
                text_parts.append(_clean_refs(c))

    for event, data in iter_sse_events(sse_text):
        if event not in ("message", "ready"):
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if "p" not in obj and isinstance(obj.get("v"), dict) and "response" in obj["v"]:
            snap = obj["v"]["response"]
            if isinstance(snap.get("fragments"), list):
                ingest(snap["fragments"])
            state.apply(obj)
            continue
        if "p" in obj:
            last_path = obj["p"]
            if "o" in obj:
                last_op = obj["o"]
        elif "v" not in obj:
            continue
        p = last_path or ""
        o = last_op
        v = obj.get("v")
        if p == "response/fragments" and o == "APPEND" and isinstance(v, list):
            ingest(v)
            state.apply(obj)
            continue
        if p == "response" and o == "BATCH" and isinstance(v, list):
            for sub in v:
                if sub.get("p") == "fragments" and sub.get("o") == "APPEND":
                    ingest(sub.get("v") or [])
        if p in ("response/fragments/-1", "response/fragments/-") and o == "BATCH" and isinstance(v, list):
            for kind, text in _batch_content_deltas(state, v):
                if kind == "think":
                    think_parts.append(text)
                else:
                    text_parts.append(text)
            state.apply(obj)
            continue
        if _CONTENT_RE.match(p) and (o in (None, "APPEND", "SET")) and v:
            frag_type = state.last_type()
            if frag_type == "THINK":
                think_parts.append(v)
            elif frag_type == "RESPONSE":
                text_parts.append(_clean_refs(v))
        state.apply(obj)
    return "".join(text_parts), "".join(think_parts)
