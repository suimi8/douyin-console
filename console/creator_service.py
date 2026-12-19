"""Creator diagnostics and replay over extracted data, with an injected model gateway."""
from __future__ import annotations

import json
import time
from typing import Any

from . import analysis_history as history
from .ai_analysis import build_report
from .ai_analysis.judge_input import build_judge_payload
from .ai_analysis.llm import generate_judge
from .creator_metrics import prepare_creator_input


async def _summary(router: Any, owner_id: str, report: dict) -> tuple[str, str | None]:
    from .ai_analyze import CUSTOM_SYSTEM_PROMPT

    # Send the calculated overview and aggregate evidence, not raw profiles or account material.
    evidence = {k: report[k] for k in ('window_days', 'overview', 'radar', 'ces', 'forecast')}
    data = json.dumps(evidence, ensure_ascii=False).replace('<', '\\u003c')
    result = await router.chat(
        [{'role': 'system', 'content': CUSTOM_SYSTEM_PROMPT},
         {'role': 'user', 'content': f'请基于以下博主诊断数据生成简明中文分析摘要。\n<data>{data}</data>'}],
        temperature=0.3, user_key=f'web:{owner_id}:creator')
    text = result.get('content')
    return (text.strip() if isinstance(text, str) else ''), result.get('model_name')


async def run_analysis(owner_id: str, data: dict, window_days: int, *,
                       use_llm: bool, gateway: Any = None, judge: bool = False,
                       model: str | None = None,
                       replay_of: dict | None = None) -> dict:
    """Run on a bounded, allowlisted sample. Never accept client or stored metrics."""
    previous = replay_of or {}
    as_of = data.get('as_of') if previous else None
    if as_of is None:
        as_of = time.time()
    profile, posts, metrics = prepare_creator_input(
        data.get('profile'), (data.get('posts') or [])[:200], window_days, as_of=as_of)
    if previous and data.get('duplicates_removed'):
        # Historical input is already deduplicated; retain the original quality note.
        metrics['duplicates_removed'] = data['duplicates_removed']
    router = gateway if use_llm else None
    mode = 'fallback' if use_llm else 'template'
    result = {'ok': True}
    model_name = None
    if judge:
        payload = build_judge_payload(profile, posts, metrics, window_days)
        report = await generate_judge(payload, model=model, router=router, user_key=f'web:{owner_id}:creator')
        if report['generated_by'] == 'llm':
            mode = 'llm'
        model_name = report['model']
        model = report['requested_model'] if model else None
        result.update(judge=report, payload_summary={k: payload[k] for k in ('data_quality', 'core_metrics', 'profile')})
    else:
        report = build_report(profile, posts, metrics, window_days)
        if router is not None:
            try:
                text, actual = await _summary(router, owner_id, report)
            except Exception:
                text = ''  # Gateway failures must not hide or invalidate the local report.
            if text:
                report['overview'].update(summary=text, summary_source='llm')
                mode, model_name = 'llm', actual
    report['metrics'] = metrics
    report['mode'] = mode
    saved_input = {'profile': profile, 'posts': posts, 'as_of': as_of,
                   'duplicates_removed': metrics['duplicates_removed'],
                   'snapshot_id': data.get('snapshot_id'), 'account_id': data.get('account_id'),
                   'use_llm': use_llm,
                   'kind': 'judge' if judge else 'analyze', 'model': model}
    saved = history.save_analysis(
        owner_id=owner_id, scope=previous.get('scope', 'creator'),
        sec_uid=previous.get('sec_uid') or profile.get('sec_uid'), aweme_id=previous.get('aweme_id'),
        # History retains the configured model on replay. report.mode records actual invocation.
        model_name=model_name or previous.get('model_name'), input_payload=saved_input,
        report=report, window_days=window_days, is_replay=bool(previous),
        replay_of_report_id=previous.get('report_id'))
    result.update(mode=mode, report=report, analysis_id=saved['report_id'],
                  report_id=saved['report_id'], snapshot_id=data.get('snapshot_id'))
    if previous:
        result['new_record'] = saved
    return result
