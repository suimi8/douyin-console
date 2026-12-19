# -*- coding: utf-8 -*-
'''AI 分析历史路由：查询 / 详情 / 删除 / 一键复刻重跑。

端点（prefix=/api/creator/ai）：
  GET    /history                 分页列表（scope/sec_uid/aweme_id/时间范围过滤）
  GET    /history/{report_id}     单条详情（含完整脱敏输入与报告）
  DELETE /history/{report_id}     删除单条
  POST   /replay                 一键复刻：按历史配置对同一目标重跑并输出新旧对比

鉴权 fail-closed：直读 auth.current_user_var（与 api._tenant_scope 同语义），
个人分析历史只认当前用户，即使管理员也不跨租户读取、复制或删除。
存储复用 console/analysis_history（独立 SQLite，不动 store.py）。
'''
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from .. import analysis_history as hist

router = APIRouter(prefix='/api/creator/ai', tags=['creator-ai-history'])


def _owner(request: Request) -> str:
    from ..auth import current_user_var
    user = current_user_var.get()
    owner = str(user.get('id') or '').strip() if isinstance(user, dict) else ''
    if not owner:
        raise HTTPException(401, '未登录')
    _require_feature(request, 'ai_copywriting')
    return owner


def _require_feature(request: Request, feature: str) -> None:
    from . import creator_insights
    creator_insights._require(request, feature)


def _int_param(value: Optional[str]) -> Optional[int]:
    if value is None or value == '':
        return None
    try:
        number = int(value)
        if not 0 <= number < 2**63:
            raise ValueError
        return number
    except ValueError:
        raise HTTPException(status_code=422, detail='时间参数必须是毫秒整数')


@router.get('/history')
async def list_history(request: Request,
                       scope: Optional[str] = None,
                       sec_uid: Optional[str] = None,
                       aweme_id: Optional[str] = None,
                       start_ms: Optional[str] = None,
                       end_ms: Optional[str] = None,
                       page: int = 1,
                       page_size: int = 20) -> Dict[str, Any]:
    owner_id = _owner(request)
    if scope is not None and scope not in ('creator', 'post'):
        raise HTTPException(status_code=422, detail='scope 必须是 creator 或 post')
    from .creator_insights import _account_id
    return {'ok': True, 'history': hist.list_history(
        owner_id, scope=scope, account_id=_account_id(request, None), sec_uid=sec_uid, aweme_id=aweme_id,
        start_ms=_int_param(start_ms), end_ms=_int_param(end_ms),
        page=page, page_size=page_size)}


@router.get('/history/{report_id}')
async def get_history(report_id: str, request: Request) -> Dict[str, Any]:
    owner_id = _owner(request)
    rec = hist.get_history(owner_id, report_id)
    if rec is None:
        raise HTTPException(status_code=404, detail='记录不存在或无权访问')
    from .creator_insights import _account_id, _check_source_account
    if isinstance(rec.get('input'), dict):
        _check_source_account(_account_id(request, None), rec['input'].get('account_id'))
    return {'ok': True, 'record': rec}


@router.delete('/history/{report_id}')
async def delete_history(report_id: str, request: Request) -> Dict[str, Any]:
    owner_id = _owner(request)
    if not hist.delete_history(owner_id, report_id):
        raise HTTPException(status_code=404, detail='记录不存在或无权访问')
    return {'ok': True, 'deleted': report_id}


class ReplayRequest(BaseModel):
    report_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    analysis_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    account_id: Optional[str] = Field(default=None, max_length=128)
    use_llm: StrictBool = False  # 每次回放均需单独同意调用模型。


def _diff_reports(old: Any, new: Any) -> Dict[str, Any]:
    '''对比新旧报告：数值指标变化 + 结论（llm/建议）字段变化。'''
    def _metrics(r: Any) -> Dict[str, float]:
        out: Dict[str, float] = {}

        def _walk(node: Any, prefix: str = '', depth: int = 0) -> None:
            if depth > 4:
                return
            if isinstance(node, dict):
                for k, v in node.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        key = (prefix + '.' + str(k)) if prefix else str(k)
                        out[key] = float(v)
                    elif isinstance(v, dict):
                        _walk(v, (prefix + '.' + str(k)) if prefix else str(k),
                              depth + 1)

        if isinstance(r, dict):
            _walk({k: v for k, v in r.items() if k not in ('generated_at', 'latency_ms')})
        return out

    om, nm = _metrics(old), _metrics(new)
    changes = []
    for k in sorted(set(om) | set(nm)):
        o, n = om.get(k), nm.get(k)
        if o is None or n is None or abs((n or 0) - (o or 0)) > 1e-9:
            changes.append({'metric': k, 'old': o, 'new': n})
    conclusions = []
    for field in ('llm_summary', 'conclusion', 'summary'):
        ov = (old or {}).get(field) if isinstance(old, dict) else None
        nv = (new or {}).get(field) if isinstance(new, dict) else None
        if ov != nv:
            conclusions.append({'field': field, 'changed': True})
    for section, field in (('overview', 'summary'), ('sections', 'verdict')):
        if ((old or {}).get(section) or {}).get(field) != ((new or {}).get(section) or {}).get(field):
            conclusions.append({'field': section + '.' + field, 'changed': True})
    return {'metric_changes': changes, 'conclusion_changes': conclusions}


@router.post('/replay')
async def replay(body: ReplayRequest, request: Request) -> Dict[str, Any]:
    from ..creator_service import run_analysis
    from .creator_insights import _account_id, _check_source_account, _llm_gateway

    owner_id = _owner(request)
    account_id = _account_id(request, body.account_id)
    if not (body.report_id or body.analysis_id) or (body.report_id and body.analysis_id and body.report_id != body.analysis_id):
        raise HTTPException(422, '缺少报告 ID 或 ID 冲突')
    rec = hist.get_history(owner_id, body.report_id or body.analysis_id)
    if rec is None:
        raise HTTPException(404, '历史记录不存在或无权访问')
    inp = rec.get('input')
    if not isinstance(inp, dict) or not ('profile' in inp or 'posts' in inp):
        raise HTTPException(422, '历史记录缺少可重放输入')
    _check_source_account(account_id, inp.get('account_id'))
    window_days = 30 if rec.get('window_days') is None else int(rec['window_days'])
    result = await run_analysis(owner_id, inp, window_days, use_llm=body.use_llm,
                                gateway=_llm_gateway() if body.use_llm else None,
                                judge=inp.get('kind') == 'judge', model=inp.get('model'), replay_of=rec)
    return {
        **result, 'replay': True,
        'original_report_id': rec['report_id'],
        'original_created_at_ms': rec.get('created_at_ms'),
        'config_reused': {'model_name': rec.get('model_name'), 'window_days': window_days,
                          'scope': rec.get('scope'), 'use_llm': body.use_llm},
        'new_report': result['report'], 'old_report': rec.get('report'),
        'diff': _diff_reports(rec.get('report'), result['report']),
    }
